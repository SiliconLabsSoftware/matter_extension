#!/usr/bin/env python3
"""Deterministic assertions for the Gavel agentic evaluation suites."""

from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

SIM_SOCKET_GLOB = "/tmp/matter-sim-*/hub.sock"
SOURCE_SUFFIXES = {".h", ".hpp", ".c", ".cpp"}
COMMISSION_MARKERS = ("Device commissioning completed with success", "Commissioned node", "pairing ble-thread")
CONTROL_MARKERS = ("chip-tool onoff", "OnOff")


def find_files(root: Path, pattern: str) -> list[Path]:
    return sorted(p for p in root.rglob(pattern) if p.is_file())


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def fail(message: str) -> int:
    print(f"FAIL: {message}")
    return 1


def check_slcp(args: argparse.Namespace) -> int:
    slcps = find_files(args.app_dir, "*.slcp")
    if not slcps:
        return fail(f"No .slcp file found under {args.app_dir}")

    # slc modify emits either "- id: <comp>" or "- package: ...\n  id: <comp>".
    pattern = re.compile(rf"^\s*(?:-\s*)?id:\s*['\"]?{re.escape(args.component)}['\"]?\s*$", re.MULTILINE)
    slcp = next((p for p in slcps if pattern.search(read(p))), None)
    if slcp is None:
        return fail(f"Component '{args.component}' not found in any .slcp under {args.app_dir}: {list(map(str, slcps))}")
    if not (slcp.parent / "autogen").is_dir():
        return fail(f"Expected generated autogen/ directory next to {slcp}")

    print(f"PASS: Found component '{args.component}' in {slcp} with autogen/ present")
    return 0


def find_enabled_server_cluster(zap_path: Path, code: int, name: str) -> str | None:
    for ep_type in json.loads(zap_path.read_text(encoding="utf-8")).get("endpointTypes", []):
        for cluster in ep_type.get("clusters", []):
            matches = cluster.get("code") == code or (cluster.get("name") or "").lower() == name.lower()
            is_server = (cluster.get("side") or "server").lower() == "server"
            if matches and is_server and cluster.get("enabled") in (1, True):
                return ep_type.get("name", "<unnamed>")
    return None


def check_zap(args: argparse.Namespace) -> int:
    zaps = find_files(args.app_dir, "*.zap")
    if not zaps:
        return fail(f"No .zap file found under {args.app_dir}")

    hit = None
    for zap_path in zaps:
        try:
            ep_name = find_enabled_server_cluster(zap_path, args.cluster_code, args.cluster_name)
        except json.JSONDecodeError as exc:
            return fail(f"Invalid JSON in {zap_path}: {exc}")
        if ep_name:
            hit = (zap_path, ep_name)
            break
    if not hit:
        return fail(
            f"Cluster '{args.cluster_name}' (code {args.cluster_code}, server, enabled) not found in {list(map(str, zaps))}"
        )
    zap_path, ep_name = hit

    # Generated code references the cluster as e.g. FixedLabel, FIXED_LABEL, or 0x00000040.
    words = re.findall(r"[A-Za-z0-9]+", args.cluster_name)
    tokens = ("".join(words), "_".join(words).upper(), f"0x{args.cluster_code:08X}")
    sources = (
        p
        for autogen in args.app_dir.rglob("autogen")
        for p in autogen.rglob("*")
        if p.suffix in SOURCE_SUFFIXES and p.is_file()
    )
    if not any(any(t in read(p) for t in tokens) for p in sources):
        return fail(
            f"Cluster enabled in {zap_path} ({ep_name}) but no generated {tokens[0]} reference found under autogen/ "
            "(project may not have been regenerated after ZAP edit)"
        )

    print(f"PASS: Cluster '{args.cluster_name}' enabled on '{ep_name}' in {zap_path} and regenerated")
    return 0


def check_elf(args: argparse.Namespace) -> int:
    elfs = [p for p in find_files(args.app_dir, "*.out") if "bootloader" not in p.name.lower()]
    if not elfs:
        return fail(f"No application .out ELF artifact found under {args.app_dir}")

    for elf in elfs:
        with elf.open("rb") as handle:
            magic = handle.read(4)
        size = elf.stat().st_size
        if magic == b"\x7fELF" and size > 100_000:
            print(f"PASS: Valid ELF found: {elf} ({size} bytes)")
            return 0
    return fail(f"Found .out file(s) {list(map(str, elfs))} but none are valid ARM ELFs > 100KB")


def check_no_sim_sessions(_args: argparse.Namespace | None = None) -> int:
    open_sockets = glob.glob(SIM_SOCKET_GLOB)
    if open_sockets:
        return fail(f"Renode session was not closed; active socket(s) remain: {open_sockets}")
    print("PASS: No active Renode simulation sessions")
    return 0


def check_renode_session(args: argparse.Namespace) -> int:
    baseline = set(json.loads(args.baseline.read_text(encoding="utf-8"))) if args.baseline.is_file() else set()
    renode_out = args.repo_root / "renode_integration" / "out"
    new_logs = [p for p in sorted(renode_out.glob("session-*.log")) if str(p) not in baseline]
    if not new_logs:
        return fail(f"No new Renode session-*.log created under {renode_out}")

    texts = [read(p) for p in new_logs]
    log_names = list(map(str, new_logs))
    if not any(m in t for t in texts for m in COMMISSION_MARKERS):
        return fail(f"New Renode log(s) {log_names} do not show successful commissioning")
    if not any(m in t for t in texts for m in CONTROL_MARKERS):
        return fail(f"New Renode log(s) {log_names} do not show chip-tool OnOff control")
    if check_no_sim_sessions():
        return 1

    print(f"PASS: Renode commissioning and chip-tool control verified ({', '.join(log_names)})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_slcp = sub.add_parser("check-slcp")
    p_slcp.add_argument("--app-dir", required=True, type=Path)
    p_slcp.add_argument("--component", required=True)
    p_slcp.set_defaults(func=check_slcp)

    p_zap = sub.add_parser("check-zap")
    p_zap.add_argument("--app-dir", required=True, type=Path)
    p_zap.add_argument("--cluster-code", required=True, type=int)
    p_zap.add_argument("--cluster-name", required=True)
    p_zap.set_defaults(func=check_zap)

    p_elf = sub.add_parser("check-elf")
    p_elf.add_argument("--app-dir", required=True, type=Path)
    p_elf.set_defaults(func=check_elf)

    p_sim = sub.add_parser("check-renode-session")
    p_sim.add_argument("--repo-root", required=True, type=Path)
    p_sim.add_argument("--baseline", required=True, type=Path)
    p_sim.set_defaults(func=check_renode_session)

    sub.add_parser("check-no-sim-sessions").set_defaults(func=check_no_sim_sessions)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
