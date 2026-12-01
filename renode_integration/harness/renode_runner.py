"""
@file renode_runner.py
@brief Run Matter Renode demo flows, sanity tests, and manual provisioning sessions.

Runs demo_flows.yaml and sanity_flows.yaml steps after commissioning, against the bundled
linux-booted-thread checkpoint. Both files share the step keys below.

Step keys:
  command        hub shell command. {var} expands extracted values
  uart: soc      send command to the Matter SoC CLI instead. expect is the prompt to wait for
  expect         regex the output must match
  expect_status  status substring. when set, no other check applies
  value          checks on the read attribute value: min, max, equals, not_equals,
                 max_len, bool, ipv6_prefix. null passes min/max.
  list           checks on a list attribute: contains, excludes, max_entries, each
  fields         {Label: value checks} for every struct field with that label
  extract        {var: regex}; group 1 is stored for later steps
  retries        extra attempts, one simulated second apart, when a check fails
  skip_unless    a failed check skips the test instead of failing it
  type: readonly_pair  read, write, read again. The write must be rejected and leave the
                 value unchanged unless writable (then value_after_write applies).
                 value/fields/expect apply to the first read. skip_if_unsupported skips
                 optional attributes.
"""

from __future__ import annotations

import ipaddress
import multiprocessing
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

from renode_config import DEMO_FLOWS, SANITY_COMMISSION_TEST, SANITY_FLOWS

import matter_sim
from matter_sim import DEFAULT_BUNDLE, DEFAULT_UART_TIMEOUT_S, MatterSim, run_shell

import test_lib

NODE_ID = 101
PASSCODE = "20202021"
DISCRIMINATOR = "3840"
COMMISSION_TIMEOUT_S = 1200
STEP_TIMEOUT_S = 300
_SKIPPED_EXIT = 2

_TOO = re.compile(r"(?:\[TOO\]|CHIP:TOO:)(.*)$")
_LABELED = re.compile(r"^([A-Za-z]\w*):\s*(.*)$")
_LIST_ENTRY = re.compile(r"^\[\d+\]:\s*(-?\d+)\b")
_ATTRIBUTE_HEADER = re.compile(r"^Endpoint:.*\bAttribute\b")


class SanitySkip(Exception):
    """A test precondition is not met, as with pytest.skip in UTF."""


def _commission(hub: object, node_id: int, timeout_s: float = COMMISSION_TIMEOUT_S) -> None:
    pair_cmd = (
        f"chip-tool pairing ble-thread {node_id} "
        f'"hex:$(cat /tmp/thread-dataset.hex)" {PASSCODE} {DISCRIMINATOR}'
    )
    print(f"Running: {pair_cmd}")
    pair_rc, pair_out = run_shell(hub, pair_cmd, timeout_s=timeout_s)
    if pair_rc != 0:
        raise RuntimeError(f"commissioning node {node_id} failed (rc={pair_rc})\n{pair_out[-2000:]}")


def _run_logged(hub: object, command: str) -> tuple[int, str]:
    print(f"Running: {command}")
    rc, report = run_shell(hub, command, STEP_TIMEOUT_S)
    report = re.sub(r"\x1b\[[0-9;]*m", "", report)
    return rc, re.sub(r"(?m)^\[host: [^\r\n]*?\] ", "", report)


def _hub_uart(sim: MatterSim, timeout_s: float = DEFAULT_UART_TIMEOUT_S) -> object:
    hub = sim.hub_uart(timeout_s)
    test_lib.write_line(hub, "")
    if test_lib.wait_for(hub, r"#\s*$", timeout=timeout_s) is None:
        report = str(hub.GetReport())
        raise RuntimeError(f"hub shell did not become ready\n{report[-2000:]}")
    return hub


def _expand(text: str, ctx: dict[str, str]) -> str:
    """Substitute {var} placeholders. JSON braces in commands are left alone."""
    def substitute(match: re.Match[str]) -> str:
        if match.group(1) not in ctx:
            raise RuntimeError(f"missing flow variable {match.group(1)!r} in {text!r}")
        return ctx[match.group(1)]

    return re.sub(r"\{(\w+)\}", substitute, text)


def _payload(report: str) -> list[str]:
    """chip-tool [TOO] log payloads, without timestamps or indentation."""
    lines = []
    for line in report.splitlines():
        if (match := _TOO.search(line)) and (payload := match.group(1).strip()):
            lines.append(payload)
    return lines


def _attribute_value(report: str) -> tuple[str, str]:
    """Label and value of the attribute logged after the read report header."""
    lines = _payload(report)
    for header, line in zip(lines, lines[1:]):
        if _ATTRIBUTE_HEADER.match(header) and (match := _LABELED.match(line)):
            return match.group(1), match.group(2).strip()
    raise RuntimeError(f"attribute value not found\n{report[-2000:]}")


def _check_value(label: str, value: str, spec: dict[str, Any], ctx: dict[str, str], *, null_ok: bool) -> None:
    def fail(reason: str) -> NoReturn:
        raise RuntimeError(f"{label}: {value!r} {reason}")

    if "equals" in spec and value != (expected := _expand(str(spec["equals"]), ctx)):
        fail(f"is not {expected!r}")
    if "not_equals" in spec and value == _expand(str(spec["not_equals"]), ctx):
        fail(f"is still {value!r}")
    if spec.get("bool") and value not in ("TRUE", "FALSE"):
        fail("is not a boolean")
    if "max_len" in spec and len(value) > spec["max_len"]:
        fail(f"is longer than {spec['max_len']}")
    if "ipv6_prefix" in spec:
        network = ipaddress.IPv6Network(_expand(spec["ipv6_prefix"], ctx), strict=False)
        try:
            encoded = bytes.fromhex(value)
        except ValueError:
            fail("is not a hex-encoded prefix")
        expected = bytes([network.prefixlen]) + network.network_address.packed[: (network.prefixlen + 7) // 8]
        if encoded != expected:
            fail(f"does not match prefix {network}")
    if "min" in spec or "max" in spec:
        if value == "null":
            if not null_ok:
                fail("is null")
            return
        try:
            number = int(value, 16) if value.lower().startswith("0x") else int(value)
        except ValueError:
            fail("is not an integer")
        if not spec.get("min", number) <= number <= spec.get("max", number):
            fail(f"is outside [{spec.get('min')}, {spec.get('max')}]")


def _check_list(report: str, spec: dict[str, Any], ctx: dict[str, str]) -> None:
    label, value = _attribute_value(report)
    if not (count_match := re.fullmatch(r"(\d+) entries", value)):
        raise RuntimeError(f"{label} is not a list: {value!r}")
    count = int(count_match.group(1))
    if count > spec.get("max_entries", count):
        raise RuntimeError(f"{label} has {count} entries, more than {spec['max_entries']}")
    if not {"contains", "excludes", "each"} & spec.keys():
        return

    entries = [int(match.group(1)) for line in _payload(report) if (match := _LIST_ENTRY.match(line))]
    if len(entries) != count:
        raise RuntimeError(f"{label}: parsed {len(entries)} of {count} entries\n{report[-2000:]}")
    if missing := set(spec.get("contains", [])) - set(entries):
        raise RuntimeError(f"{label} is missing {sorted(missing)}: {entries}")
    if present := set(spec.get("excludes", [])) & set(entries):
        raise RuntimeError(f"{label} must not contain {sorted(present)}: {entries}")
    for entry in entries:
        _check_value(f"{label} entry", str(entry), spec.get("each", {}), ctx, null_ok=False)


def _check_report(step: dict[str, Any], report: str, ctx: dict[str, str]) -> None:
    """Content checks shared by command steps and the first read of a readonly_pair."""
    if (expect := step.get("expect")) and not re.search(expect, report):
        raise RuntimeError(f"pattern {expect!r} not found\n{report[-2000:]}")
    if "value" in step:
        _check_value(*_attribute_value(report), step["value"], ctx, null_ok=True)
    if "list" in step:
        _check_list(report, step["list"], ctx)
    for label, spec in step.get("fields", {}).items():
        for line in _payload(report):
            if (match := _LABELED.match(line)) and match.group(1) == label:
                _check_value(label, match.group(2).strip(), spec, ctx, null_ok=False)


def _check_step(step: dict[str, Any], rc: int, report: str, ctx: dict[str, str]) -> None:
    if expect_status := step.get("expect_status"):
        if not re.search(re.escape(expect_status), report, re.I):
            raise RuntimeError(f"expected status {expect_status!r} in output\n{report[-2000:]}")
        return

    _check_report(step, report, ctx)
    for key, pattern in step.get("extract", {}).items():
        if not (match := re.search(pattern, report, re.DOTALL)):
            raise RuntimeError(f"extract {key!r} failed for pattern {pattern!r}\n{report[-2000:]}")
        ctx[key] = match.group(1).strip()

    if rc != 0 and "status = 0x00 (SUCCESS)" not in report:
        raise RuntimeError(f"command failed with exit code {rc}\n{report[-2000:]}")


def _read_fingerprint(rc: int, report: str) -> str:
    fingerprint = "\n".join(
        line for line in _payload(report)
        if not re.match(r"^(?:Device|Endpoint|Cluster|Attribute|DataVersion):", line)
    )
    if rc != 0 or not fingerprint or re.search(
        r"Run command failure|status\s*=\s*0x(?!0+\b)[0-9a-f]+", report, re.I
    ):
        raise RuntimeError(f"attribute read failed (rc={rc})\n{report[-2000:]}")
    return fingerprint


def _run_readonly_pair(step: dict[str, Any], hub: object, ctx: dict[str, str]) -> None:
    """Read, write, read again: unsupported writes must be rejected and leave the value unchanged."""
    read_cmd = _expand(step["read"], ctx)
    read_rc, read_out = _run_logged(hub, read_cmd)
    if step.get("skip_if_unsupported") and "UNSUPPORTED_ATTRIBUTE" in read_out:
        print("Skipping optional attribute (unsupported on DUT)")
        return

    baseline = _read_fingerprint(read_rc, read_out)
    _check_report(step, read_out, ctx)
    writable = step.get("writable", False)
    write_rc, write_out = _run_logged(hub, _expand(step["write"], ctx))
    if not writable:
        if not re.search(r"\bUNSUPPORTED_WRITE\b|status\s*=\s*0x0*88\b", write_out, re.I):
            raise RuntimeError(f"expected unsupported write\n{write_out[-2000:]}")
    elif write_rc != 0:
        raise RuntimeError(f"attribute write failed (rc={write_rc})\n{write_out[-2000:]}")

    again_rc, again_out = _run_logged(hub, read_cmd)
    again = _read_fingerprint(again_rc, again_out)
    if writable:
        if "value_after_write" in step:
            _check_value(*_attribute_value(again_out), step["value_after_write"], ctx, null_ok=False)
    elif again != baseline:
        raise RuntimeError(f"attribute changed after unsupported write\nbefore:\n{baseline}\nafter:\n{again}")


def _run_soc_step(step: dict[str, Any], soc: object | None) -> None:
    if soc is None:
        raise RuntimeError("flow has no SoC UART")
    command = step["command"]
    expect = step.get("expect", r"chip>\s*$|>\s*$")
    print(f"SoC command: {command}")
    test_lib.write_line(soc, command)
    if test_lib.wait_for(soc, expect, timeout=STEP_TIMEOUT_S) is None:
        report = str(soc.GetReport())
        raise RuntimeError(f"SoC command {command!r} timed out waiting for {expect!r}\n{report[-2000:]}")


def _run_step(step: dict[str, Any], hub: object, soc: object | None, ctx: dict[str, str]) -> None:
    if step.get("type") == "readonly_pair":
        _run_readonly_pair(step, hub, ctx)
        return
    if step.get("uart") == "soc":
        _run_soc_step(step, soc)
        return

    command = _expand(step["command"], ctx)
    attempts = 1 + step.get("retries", 0)
    for attempt in range(1, attempts + 1):
        rc, report = _run_logged(hub, command)
        try:
            _check_step(step, rc, report, ctx)
            return
        except RuntimeError as exc:
            reason = str(exc).splitlines()[0]
            if attempt < attempts:
                print(f"Retrying: {reason}")
                test_lib.delay(1)
                continue
            if step.get("skip_unless"):
                raise SanitySkip(reason) from exc
            raise


def _run_flow(steps: list[dict[str, Any]], hub: object, soc: object | None = None) -> None:
    """Run flow steps in order. Raises SanitySkip when a ``skip_unless`` precondition fails."""
    ctx: dict[str, str] = {}
    for step in steps:
        _run_step(step, hub, soc, ctx)


def run_demo(
    elf: Path,
    app: str | None,
    *,
    extra_elf: Path | None = None,
    board: str,
    interactive: bool = False,
) -> None:
    """Commission, then run the demo flow or an interactive hub session."""
    elf = elf.resolve()
    flow = DEMO_FLOWS[app] if app else None
    if flow is None and not interactive:
        raise ValueError("nothing to run: pass --app or --interactive")

    dual = bool(flow and flow.get("extra_app"))
    if dual and extra_elf is None:
        raise ValueError(f"{app} requires its companion ELF ({flow['extra_app']})")
    if extra_elf is not None and not dual:
        raise ValueError("companion ELF supplied for an app without a companion")

    sim = MatterSim(DEFAULT_BUNDLE, socket_consoles=interactive)
    try:
        sim.load_thread_checkpoint()
        hub = _hub_uart(sim)

        if dual:
            # Both ELFs use the same commissioning identity. Pair the light
            # before attaching the switch so discovery has a single candidate.
            sim.attach_matter_soc(
                board, extra_elf.resolve(), machine_name="matter_soc_light", cli_port=3453
            )
            sim.soc_uart(machine_name="matter_soc_light")
            _commission(hub, int(flow["light_node"]))

        sim.attach_matter_soc(board, elf)
        soc = sim.soc_uart()
        _commission(hub, int(flow["switch_node"]) if dual else NODE_ID)

        if interactive:
            print("Device commissioned. Enter hub shell commands. exit, Ctrl-D, or Ctrl-C to close.")
            matter_sim.interactive_hub(hub, STEP_TIMEOUT_S)
        else:
            _run_flow(flow["steps"], hub, soc)
    finally:
        sim.close()


def run_provision(
    matter_elf: Path,
    nvm3_hex: Path,
    *,
    board: str = "brd4187c",
    provision_image: Path | None = None,
    timeout: float = DEFAULT_UART_TIMEOUT_S,
) -> None:
    """Mount provisioning tools and open the hub prompt with an uncommissioned SoC."""
    sim = MatterSim(DEFAULT_BUNDLE, socket_consoles=True)
    try:
        sim.load_thread_checkpoint()
        hub = _hub_uart(sim, timeout)
        sim.attach_provision_image(provision_image)
        sim.mount_provision(hub, timeout)

        sim.pause()
        sim.attach_matter_soc(board, matter_elf, extra_hex=nvm3_hex)
        sim.soc_uart(timeout)
        sim.start()
        print(
            "Manual provisioning session, device has not been commissioned.\n"
            "Wait for provisioning readiness and read the BLE address from the SoC UART log.\n"
            "Enter non-interactive guest shell commands. exit, Ctrl-D or Ctrl-C closes."
        )
        matter_sim.interactive_hub(hub, timeout)
    finally:
        sim.close()


def run_sanity_commission(elf: Path, *, board: str, save_path: Path) -> None:
    """Commission, run the commission sanity flow, and save a commissioned checkpoint."""
    save_path = save_path.resolve()
    sim = MatterSim(DEFAULT_BUNDLE, socket_consoles=False)
    try:
        sim.load_thread_checkpoint()
        hub = _hub_uart(sim)
        sim.attach_matter_soc(board, elf.resolve())
        sim.soc_uart()
        _commission(hub, NODE_ID)
        _run_flow(SANITY_FLOWS[SANITY_COMMISSION_TEST]["steps"], hub)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        sim.save(save_path)
        print(f"Saved commissioned checkpoint: {save_path}")
    finally:
        sim.close()


def _run_sanity_test(name: str, checkpoint: Path) -> None:
    """Restore the commissioned checkpoint and run one sanity flow. Exit code reports the result."""
    sim = MatterSim(DEFAULT_BUNDLE, socket_consoles=False)
    try:
        sim.load_thread_checkpoint(checkpoint=checkpoint)
        hub = _hub_uart(sim)
        sim.soc_uart()
        _run_flow(SANITY_FLOWS[name]["steps"], hub)
    except SanitySkip as exc:
        print(f"Sanity test {name} skipped: {exc}", flush=True)
        sys.exit(_SKIPPED_EXIT)
    except Exception as exc:
        print(f"Sanity test {name} failed: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
    finally:
        sim.close()
    print(f"Sanity test {name} passed", flush=True)


def run_sanity_tests(
    names: Sequence[str],
    *,
    checkpoint: Path | None = None,
    elf: Path | None = None,
    board: str | None = None,
    save_path: Path | None = None,
) -> list[str]:
    """Run sanity flows, each from a fresh restore of a commissioned checkpoint.

    Without ``checkpoint``, commission ``elf`` first and keep the checkpoint at
    ``save_path`` (or a temporary file). Returns the names of failed tests;
    tests skipped on an unmet precondition are not failures.
    """
    with tempfile.TemporaryDirectory() as tmp:
        if checkpoint is None:
            checkpoint = save_path or Path(tmp) / "commissioned.save"
            run_sanity_commission(elf, board=board, save_path=checkpoint)

        # Renode cannot load a second emulation in one process, so each test gets its own.
        spawn = multiprocessing.get_context("spawn")
        failed, skipped = [], []
        for name in names:
            print(f"=== Sanity test {name}", flush=True)
            process = spawn.Process(target=_run_sanity_test, args=(name, checkpoint))
            process.start()
            process.join()
            if process.exitcode == _SKIPPED_EXIT:
                skipped.append(name)
            elif process.exitcode != 0:
                print(f"Sanity test {name} failed (exit code {process.exitcode})", file=sys.stderr)
                failed.append(name)

    if len(names) > 1:
        passed = len(names) - len(failed) - len(skipped)
        print(f"Sanity summary: {passed} passed, {len(skipped)} skipped, {len(failed)} failed")
        for name in skipped:
            print(f"  SKIPPED {name}")
        for name in failed:
            print(f"  FAILED {name}")
    return failed
