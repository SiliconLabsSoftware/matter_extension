#!/usr/bin/env python3
"""Matter OTA test helper: build images, run the OTA provider on the Matter Hub, check DUT UART logs."""

from __future__ import annotations

import argparse
import os
import re
import select
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR.parent / "slab-matter-hub" / "scripts"))
import hub  # noqa: E402

SINGLE_OTA_TOOL = "third_party/matter_sdk/src/app/ota_image_tool.py"
MULTI_OTA_TOOL = "third_party/matter_sdk/scripts/tools/silabs/ota/ota_multi_image_tool.py"
REMOTE_OTA_DIR = "/home/ubuntu/ota"
OTA_PROVIDER_BIN = "/home/ubuntu/connectedhomeip/out/ota-provider/chip-ota-provider-app"
PROVIDER_PID = "/tmp/ota-provider.pid"
PROVIDER_LOG = "/tmp/ota-provider.log"
PROVIDER_KVS = "/tmp/ota-provider.kvs"
UART_BAUD = 115200
DEFAULT_VENDOR_ID = "0xFFF1"
DEFAULT_PRODUCT_ID = "0x8005"

DOWNLOAD_MARKER = "OTA image downloaded successfully"
# Logged at every boot. Zephyr apps print "<string>, <number>".
BOOT_VERSION_RE = re.compile(r"Current Software Version: (?:[^\r\n]*, )?(\d+)")
# Reported as notes only.
NOTE_MARKERS = (
    "Failed to confirm image",
    "is different than the expected sw version",
)


def q(value: str) -> str:
    return shlex.quote(value)


def run_tool(argv: List[str]) -> int:
    print("+ " + " ".join(q(a) for a in argv), file=sys.stderr)
    return subprocess.run(argv).returncode


def need_file(path: str) -> Optional[int]:
    if not Path(path).is_file():
        print(f"file not found: {path}", file=sys.stderr)
        return 1
    return None


def remote_sh(host: str, script: str, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    return hub.run_ssh(host, [f"sh -c {q(script)}"], timeout=timeout)


def cmd_gbl(args: argparse.Namespace) -> int:
    if (code := need_file(args.s37)) is not None:
        return code
    if args.series == 2:
        argv = [args.commander, "gbl", "create", args.out, "--compress", "lzma", "--app", args.s37]
    else:
        argv = [args.commander, "gbl4", "create", args.out, "--compress", "lzma", "--data", args.s37]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    return run_tool(argv)


def cmd_flash(args: argparse.Namespace) -> int:
    if (code := need_file(args.s37)) is not None:
        return code
    if args.masserase:
        erase_argv = [args.commander, "device", "masserase"]
        if args.device:
            erase_argv += ["--device", args.device]
        if args.serialno:
            erase_argv += ["--serialno", args.serialno]
        if (code := run_tool(erase_argv)) != 0:
            return code
    argv = [args.commander, "flash", args.s37]
    if args.device:
        argv += ["--device", args.device]
    if args.serialno:
        argv += ["--serialno", args.serialno]
    return run_tool(argv)


def cmd_ota(args: argparse.Namespace) -> int:
    if (code := need_file(args.gbl)) is not None:
        return code
    tool = Path(args.repo_root) / (MULTI_OTA_TOOL if args.multi else SINGLE_OTA_TOOL)
    common = [
        "-v", args.vendor_id,
        "-p", args.product_id,
        "-vn", str(args.ota_version),
        "-vs", args.ota_version_str,
        "-da", "sha256",
    ]
    if args.multi:
        tail = [
            "--app-input-file", args.gbl,
            "--app-version", str(args.ota_version),
            "--app-version-str", args.ota_version_str,
        ]
    else:
        tail = [args.gbl]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    return run_tool([sys.executable, str(tool), "create", *common, *tail, args.out])


def cmd_upload(args: argparse.Namespace) -> int:
    if (code := need_file(args.file)) is not None:
        return code
    host = hub.require_host()
    proc = remote_sh(host, f"mkdir -p {q(REMOTE_OTA_DIR)}")
    if (code := hub.ssh_failure_exit(host, proc)) is not None:
        return code
    if proc.returncode != 0:
        return hub.print_proc(proc)
    remote = f"{REMOTE_OTA_DIR}/{Path(args.file).name}"
    scp_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    rc = subprocess.run(
        ["scp", *hub.SSH_OPTS, args.file, f"{hub.HUB_USER}@{scp_host}:{remote}"]
    ).returncode
    if rc == 0:
        print(remote)
    return rc


def cmd_provider_start(args: argparse.Namespace) -> int:
    host = hub.require_host()
    script = "\n".join([
        f"if [ -f {q(PROVIDER_PID)} ] && kill -0 \"$(cat {q(PROVIDER_PID)})\" 2>/dev/null; then"
        " echo 'provider already running' >&2; exit 4; fi",
        f"test -x {q(OTA_PROVIDER_BIN)} || {{ echo 'provider binary not found: {OTA_PROVIDER_BIN}' >&2; exit 2; }}",
        f"test -f {q(args.ota)} || {{ echo 'ota file not found: {args.ota}' >&2; exit 3; }}",
        "" if args.keep_state else f"rm -f {q(PROVIDER_KVS)}",
        f"nohup {q(OTA_PROVIDER_BIN)} -f {q(args.ota)} --KVS {q(PROVIDER_KVS)}"
        f" > {q(PROVIDER_LOG)} 2>&1 < /dev/null &",
        f"echo $! > {q(PROVIDER_PID)}",
        "sleep 2",
        f"kill -0 \"$(cat {q(PROVIDER_PID)})\" && echo \"pid=$(cat {q(PROVIDER_PID)}) log={PROVIDER_LOG}\"",
    ])
    proc = remote_sh(host, script, timeout=30)
    if (code := hub.ssh_failure_exit(host, proc)) is not None:
        return code
    return hub.print_proc(proc)


def cmd_provider_log(args: argparse.Namespace) -> int:
    host = hub.require_host()
    proc = remote_sh(host, f"tail -n {int(args.lines)} {q(PROVIDER_LOG)}")
    if (code := hub.ssh_failure_exit(host, proc)) is not None:
        return code
    return hub.print_proc(proc)


def cmd_provider_status(args: argparse.Namespace) -> int:
    host = hub.require_host()
    script = "\n".join([
        "ps -eo pid,lstart,args | grep -E 'chip-ota-provider|chip-tool' | grep -v grep || echo 'no provider or chip-tool process'",
        f"cat {q(PROVIDER_PID)} 2>/dev/null | sed 's/^/skill pid file: /' || echo 'no skill pid file'",
        "ss -ltnup 2>/dev/null | grep -E ':5540\\b' || echo 'nothing listening on 5540'",
    ])
    proc = remote_sh(host, script, timeout=30)
    if (code := hub.ssh_failure_exit(host, proc)) is not None:
        return code
    return hub.print_proc(proc)


def cmd_provider_stop(args: argparse.Namespace) -> int:
    host = hub.require_host()
    pid_source = f"echo {int(args.pid)}" if args.pid else f"cat {q(PROVIDER_PID)} 2>/dev/null"
    script = "\n".join([
        f"P=$({pid_source})",
        "if [ -z \"$P\" ]; then echo 'no provider pid' >&2; exit 1; fi",
        "if ! ps -p \"$P\" -o args= | grep -q chip-ota-provider-app; then"
        " echo \"pid=$P is not a running chip-ota-provider-app\" >&2; exit 1; fi",
        "kill \"$P\"; sleep 2; kill -0 \"$P\" 2>/dev/null && kill -9 \"$P\"",
        f"rm -f {q(PROVIDER_PID)}",
        "echo \"stopped pid=$P\"",
    ])
    proc = remote_sh(host, script, timeout=30)
    if (code := hub.ssh_failure_exit(host, proc)) is not None:
        return code
    return hub.print_proc(proc)


def report(text: str, expected_version: Optional[int] = None) -> int:
    """Pass when the DUT boots after the download completes, on any platform."""
    text = text.replace("\0", "")
    for note in NOTE_MARKERS:
        if note in text:
            print(f"NOTE: found '{note}'")

    _, downloaded, after = text.rpartition(DOWNLOAD_MARKER)
    if not downloaded:
        print(f"MISSING: '{DOWNLOAD_MARKER}'\nFAIL")
        return 1
    boot = BOOT_VERSION_RE.search(after)
    if not boot:
        print("MISSING: 'Current Software Version' boot line after the download\nFAIL")
        return 1

    version = int(boot.group(1))
    print(f"booted software version after OTA: {version}")
    if expected_version is not None and version != expected_version:
        print(f"MISMATCH: expected software version {expected_version}\nFAIL")
        return 1
    print("PASS: image downloaded and DUT rebooted")
    return 0


def cmd_verify_log(args: argparse.Namespace) -> int:
    if (code := need_file(args.file)) is not None:
        return code
    return report(Path(args.file).read_text(encoding="utf-8", errors="replace"), args.expected_version)


def capture(port: str, baud: int, seconds: float) -> str:
    import termios
    import tty

    fd = os.open(port, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        tty.setraw(fd)
        attrs = termios.tcgetattr(fd)
        speed = getattr(termios, f"B{baud}")
        attrs[4] = attrs[5] = speed
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        chunks: List[bytes] = []
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            ready, _, _ = select.select([fd], [], [], min(left, 0.5))
            if not ready:
                continue
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError as err:
                print(f"serial port read failed, stopping capture: {err}", file=sys.stderr)
                break
            if not chunk:
                # A readable fd with no data means the port hung up.
                print("serial port disconnected, stopping capture", file=sys.stderr)
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def cmd_uart_capture(args: argparse.Namespace) -> int:
    if os.name == "nt":
        print("uart-capture needs a POSIX serial device (Linux or macOS).", file=sys.stderr)
        return 1
    text = capture(args.port, args.baud, args.seconds)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(text, encoding="utf-8")
    print(f"captured {len(text)} chars to {args.out}")
    return report(text, args.expected_version)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Matter OTA test helper")
    sub = parser.add_subparsers(dest="command", required=True)

    def commander_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--commander", default="commander", help="Commander CLI path")

    def expected_version_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--expected-version", type=int, default=None, help="Fail unless the DUT boots this version")

    p = sub.add_parser("gbl", help="Create GBL from .s37 (commander gbl or gbl4)")
    p.add_argument("--series", type=int, choices=[2, 3], required=True)
    p.add_argument("--s37", required=True)
    p.add_argument("--out", required=True)
    commander_arg(p)
    p.set_defaults(func=cmd_gbl)

    p = sub.add_parser("flash", help="Flash .s37 to the DUT with commander")
    p.add_argument("--s37", required=True)
    p.add_argument("--serialno", default=None, help="J-Link or debug adapter serial")
    p.add_argument("--device", default=None, help="Part number, for example SiMG301M104LIL")
    p.add_argument("--masserase", action="store_true", help="Run commander device masserase before flashing")
    commander_arg(p)
    p.set_defaults(func=cmd_flash)

    p = sub.add_parser("ota", help="Create .ota from .gbl")
    p.add_argument("--gbl", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--ota-version", type=int, required=True)
    p.add_argument("--ota-version-str", required=True)
    p.add_argument("--vendor-id", default=DEFAULT_VENDOR_ID)
    p.add_argument("--product-id", default=DEFAULT_PRODUCT_ID)
    p.add_argument("--multi", action="store_true", help="Use the multi-image tool")
    p.add_argument("--repo-root", default=".", help="matter_extension root")
    p.set_defaults(func=cmd_ota)

    p = sub.add_parser("upload", help="Copy .ota to the Matter Hub")
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("provider-start", help="Start OTA provider in background on the hub")
    p.add_argument("--ota", required=True, help="Remote .ota path on the hub")
    p.add_argument(
        "--keep-state",
        action="store_true",
        help="Keep the provider KVS so it stays commissioned (use when only the .ota changes)",
    )
    p.set_defaults(func=cmd_provider_start)

    p = sub.add_parser("provider-log", help="Tail OTA provider log on the hub")
    p.add_argument("--lines", type=int, default=200)
    p.set_defaults(func=cmd_provider_log)

    p = sub.add_parser("provider-status", help="Show OTA provider and chip-tool processes on the hub")
    p.set_defaults(func=cmd_provider_status)

    p = sub.add_parser("provider-stop", help="Stop the OTA provider (pid file, or --pid)")
    p.add_argument("--pid", type=int, default=None, help="Stop this PID if it is chip-ota-provider-app")
    p.set_defaults(func=cmd_provider_stop)

    p = sub.add_parser("uart-capture", help="Capture DUT UART for a fixed time, then check markers")
    p.add_argument("--port", required=True)
    p.add_argument("--baud", type=int, default=UART_BAUD)
    p.add_argument("--seconds", type=float, default=420)
    p.add_argument("--out", required=True)
    expected_version_arg(p)
    p.set_defaults(func=cmd_uart_capture)

    p = sub.add_parser("verify-log", help="Check markers in a saved DUT log")
    p.add_argument("--file", required=True)
    expected_version_arg(p)
    p.set_defaults(func=cmd_verify_log)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
