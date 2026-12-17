#!/usr/bin/env python3
"""Run Gavel agentic evaluation suites locally or in CI."""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVALS_DIR.parent
MANIFEST_PATH = EVALS_DIR / "manifest.json"
OUT_DIR = EVALS_DIR / "out"
RENODE_OUT = REPO_ROOT / "renode_integration" / "out"
GAVEL_RELEASE_REPO = "SiliconLabsSoftware/gavel"
GAVEL_EXE = "gavel.exe" if platform.system() == "Windows" else "gavel"
SIM_SOCKET_GLOB = "/tmp/matter-sim-*/hub.sock"
PLACEHOLDERS = ("REPO_ROOT", "WORK_DIR", "LOG_DIR", "SESSION_LOG_BASELINE")


def find_gavel_binary(explicit: str | None) -> Path | None:
    candidates = [
        Path(explicit).expanduser() if explicit else None,
        REPO_ROOT / GAVEL_EXE,
        OUT_DIR / "bin" / GAVEL_EXE,
        shutil.which("gavel"),
    ]
    for candidate in filter(None, candidates):
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def check_gavel(gavel_bin: Path | None) -> tuple[str | None, str | None]:
    """Return (version, error) for a gavel binary that must support --local."""
    if gavel_bin is None:
        return None, "gavel binary not found. Install the latest release with --install-gavel or place it on PATH."
    proc = subprocess.run([str(gavel_bin), "--local", "version"], capture_output=True, text=True, check=False)
    output = f"{proc.stdout}\n{proc.stderr}".strip()
    if proc.returncode != 0:
        detail = output.splitlines()[0] if output else f"exit {proc.returncode}"
        return None, f"gavel at {gavel_bin} does not support '--local' ({detail}). Upgrade with --install-gavel or pass --gavel-bin."
    match = re.search(r"\d+\.\d+\.\d+", output)
    return (match.group(0) if match else output.splitlines()[-1]), None


def release_asset_suffix() -> str:
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower())
    os_name = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    if not arch or not os_name:
        raise RuntimeError(f"Unsupported platform: {platform.system()} {platform.machine()}")
    # Gavel only publishes an amd64 Windows build.
    return f"{os_name}-{'amd64' if os_name == 'windows' else arch}.zip"


def resolve_release_asset(version: str | None, suffix: str) -> tuple[str, str]:
    if version:
        tag = version if version.startswith("v") else f"v{version}"
        asset_name = f"gavel-{tag[1:]}-{suffix}"
        return asset_name, f"https://github.com/{GAVEL_RELEASE_REPO}/releases/download/{tag}/{asset_name}"

    api_url = f"https://api.github.com/repos/{GAVEL_RELEASE_REPO}/releases/latest"
    req = urllib.request.Request(api_url, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.load(resp)
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if name.startswith("gavel-") and name.endswith(suffix):
            return name, asset["browser_download_url"]
    raise RuntimeError(f"No asset matching gavel-*-{suffix} in latest release of {GAVEL_RELEASE_REPO}")


def install_gavel(version: str | None = None) -> Path:
    asset_name, url = resolve_release_asset(version, release_asset_suffix())
    bin_dir = OUT_DIR / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    zip_path = bin_dir / asset_name

    print(f"Downloading {url} ...", flush=True)
    urllib.request.urlretrieve(url, zip_path)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(bin_dir)
    finally:
        zip_path.unlink(missing_ok=True)

    gavel_path = bin_dir / GAVEL_EXE
    if not gavel_path.is_file():
        raise RuntimeError(f"Expected {gavel_path} after extracting {asset_name}")
    gavel_path.chmod(gavel_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Installed gavel to {gavel_path}", flush=True)
    return gavel_path


def ensure_local_ai_config() -> None:
    cfg_path = Path.home() / ".silabs" / "gavel" / "ai-configuration.json"
    if not cfg_path.exists():
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text('{"paths":{},"llm_hosts":[]}\n', encoding="utf-8")


def resolve_suites(manifest: dict[str, Any], selection: str) -> list[dict[str, Any]]:
    by_id = {s["id"]: s for s in manifest["suites"]}
    if selection == "all":
        return list(by_id.values())
    requested = [s.strip() for s in selection.split(",") if s.strip()]
    missing = [s for s in requested if s not in by_id]
    if missing:
        raise SystemExit(f"Unknown suite(s): {', '.join(missing)}. Available: {', '.join(by_id)}")
    return [by_id[s] for s in requested]


def render_placeholders(text: str, values: dict[str, str]) -> str:
    for key in PLACEHOLDERS:
        # Escape backslashes so Windows paths stay valid inside JSON strings.
        text = text.replace("{{" + key + "}}", values[key].replace("\\", "\\\\"))
    return text


def resolve_skills(harness: dict[str, Any] | None, suites: list[dict[str, Any]]) -> dict[str, Path | None]:
    """Map each required skill to its SKILL.md: in-repo .agents/skills first, then the harness skills registry."""
    search_dirs = [REPO_ROOT / ".agents" / "skills"]
    if harness and harness.get("skills_dir"):
        search_dirs.append(Path(harness["skills_dir"]).expanduser())
    required = sorted({name for s in suites for name in s.get("required_skills", [])})
    return {
        name: next((d / name / "SKILL.md" for d in search_dirs if (d / name / "SKILL.md").is_file()), None)
        for name in required
    }


def run_preflight(
    agent: str, harness: dict[str, Any] | None, suites: list[dict[str, Any]], skills: dict[str, Path | None]
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if not harness or not harness.get("enabled"):
        errors.append(f"Harness '{agent}' is not enabled in {MANIFEST_PATH}.")
    else:
        binary = harness.get("binary")
        search_path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")])
        if binary and not shutil.which(binary, path=search_path):
            errors.append(f"Agent CLI binary '{binary}' for harness '{agent}' not found on PATH.")
        env_var = harness.get("env_var")
        if env_var and not os.environ.get(env_var):
            warnings.append(f"{env_var} is not set; relying on local interactive login for '{agent}'.")

    missing_skills = [name for name, path in skills.items() if path is None]
    if missing_skills:
        where = f"{REPO_ROOT / '.agents' / 'skills'} or {harness.get('skills_dir') if harness else 'harness skills_dir'}"
        errors.append(f"Required skill(s) not installed in {where}: {', '.join(missing_skills)}")

    if any(s.get("requires_renode") for s in suites):
        bundle_dir = RENODE_OUT / "bundle"
        required = [bundle_dir / "renode" / "renode", bundle_dir / "linux-booted-thread.save", bundle_dir / "test_lib"]
        missing = [str(p.relative_to(REPO_ROOT)) for p in required if not p.exists()]
        if missing:
            errors.append(
                "Renode bundle incomplete (run python3 renode_integration/scripts/fetch_bundle.py): " + ", ".join(missing)
            )

    if any(s.get("requires_sdk") for s in suites):
        for tool, slt_glob in (
            ("slc", "~/.silabs/slt/installs/archive/slc-cli*/slc_cli/slc"),
            ("zap-cli", "~/.silabs/slt/installs/archive/zap*/zap-cli"),
        ):
            if not shutil.which(tool) and not glob.glob(os.path.expanduser(slt_glob)):
                warnings.append(f"{tool} not found on PATH or default SLT path (relying on silabs-tool-locator MCP).")

    dummy_values = dict.fromkeys(PLACEHOLDERS, "/tmp/placeholder")
    for suite in suites:
        suite_path = EVALS_DIR / suite["path"]
        try:
            json.loads(render_placeholders(suite_path.read_text(encoding="utf-8"), dummy_values))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid suite file {suite_path}: {exc}")

    return errors, warnings


def list_matter_sim_sockets() -> set[Path]:
    return {Path(p) for p in glob.glob(SIM_SOCKET_GLOB)}


def close_leaked_renode_sessions(before: set[Path]) -> list[str]:
    closed: list[str] = []
    for sock_path in sorted(list_matter_sim_sockets() - before):
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10.0)
                conn.connect(str(sock_path))
                conn.sendall(b"null\n")
                conn.recv(4096)
            closed.append(str(sock_path))
        except OSError:
            pass
    return closed


def find_latest_result(result_dir: Path) -> Path | None:
    files = sorted(result_dir.glob("gavel_result_*.json"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def evaluate_suite_result(
    suite_meta: dict[str, Any],
    gavel_rc: int,
    result_path: Path | None,
    min_score: float,
) -> dict[str, Any]:
    data = json.loads(result_path.read_text(encoding="utf-8")) if result_path else {}
    summary = data.get("summary", {})
    asserts = summary.get("assertion_summary", {})
    stats = summary.get("agent_statistics") or {}

    record: dict[str, Any] = {
        "suite_id": suite_meta["id"],
        "gavel_rc": gavel_rc,
        "result_path": str(result_path) if result_path else None,
        "average_score": float(summary.get("average_score", 0.0)),
        "total_benchmarks": int(summary.get("total_tests", 0)),
        "error_count": int(summary.get("errors", 0)),
        "assertions_passed": int(asserts.get("passed", 0)),
        "assertions_failed": int(asserts.get("failed", 0)),
        "assertions_total": int(asserts.get("total", 0)),
        "duration_s": float(stats.get("duration_nanoseconds", 0)) / 1e9,
        "input_tokens": int(stats.get("input_token_count", 0)),
        "output_tokens": int(stats.get("output_token_count", 0)),
        "cost_usd": float(stats.get("cost_usd", 0.0)),
        "benchmarks": data.get("tests", []),
        "assertions": data.get("assertions", []),
    }

    reasons = []
    if gavel_rc != 0:
        reasons.append(f"gavel exited with code {gavel_rc}")
    if not result_path:
        reasons.append("missing gavel result JSON")
    if record["error_count"]:
        reasons.append(f"{record['error_count']} benchmark error(s)")
    if record["assertions_failed"]:
        reasons.append(f"{record['assertions_failed']} assertion(s) failed")
    if record["total_benchmarks"] and record["average_score"] < min_score:
        reasons.append(f"average score {record['average_score']:.2f} < min_score {min_score:.2f}")

    record["reasons"] = reasons
    record["passed"] = not reasons
    return record


def format_markdown_summary(agent: str, results: list[dict[str, Any]]) -> str:
    lines = [
        f"## Gavel Agentic Evaluation Summary (`{agent}`)",
        "",
        "| Suite | Status | Benchmarks | Avg Score | Assertions | Duration (s) | Tokens (in/out) |",
        "|-------|--------|------------|-----------|------------|--------------|-----------------|",
    ]
    for r in results:
        lines.append(
            f"| `{r['suite_id']}` | {'PASS' if r['passed'] else 'FAIL'} | {r['total_benchmarks']} "
            f"(err: {r['error_count']}) | {r['average_score']:.2f} | "
            f"{r['assertions_passed']}/{r['assertions_total']} | {r['duration_s']:.1f} | "
            f"{r['input_tokens']}/{r['output_tokens']} |"
        )
    failures = [r for r in results if not r["passed"]]
    if failures:
        lines += ["", "### Failure Details"]
        for r in failures:
            lines.append(f"- `{r['suite_id']}`: {', '.join(r['reasons'])}")
            lines += [
                f"  - Assertion `{a.get('label')}` failed: {a.get('message')}" for a in r["assertions"] if not a.get("passed")
            ]
            lines += [f"  - Benchmark `{b.get('label')}` error: {b.get('error')}" for b in r["benchmarks"] if b.get("error")]
    lines.append("")
    return "\n".join(lines)


def run_suite(
    gavel_bin: Path,
    args: argparse.Namespace,
    harness: dict[str, Any],
    suite_meta: dict[str, Any],
    run_root: Path,
) -> dict[str, Any]:
    suite_id = suite_meta["id"]
    suite_dir = run_root / suite_id
    work_dir = suite_dir / "workspace"
    log_dir = suite_dir / "logs"
    work_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    # q-and-a prompts run in suite_dir and project-directory prompts in work_dir;
    # both need the branch's .agents/skills to be discoverable.
    for target_dir in (suite_dir, work_dir):
        link = target_dir / ".agents"
        if not os.path.lexists(link):
            link.symlink_to(REPO_ROOT / ".agents")

    # Assertions only inspect Renode session logs created after this baseline.
    baseline_file = log_dir / "renode-session-baseline.json"
    baseline_logs = sorted(str(p) for p in RENODE_OUT.glob("session-*.log"))
    baseline_file.write_text(json.dumps(baseline_logs, indent=2) + "\n", encoding="utf-8")

    rendered_suite = suite_dir / f"{suite_id}.json"
    values = {
        "REPO_ROOT": str(REPO_ROOT),
        "WORK_DIR": str(work_dir),
        "LOG_DIR": str(log_dir),
        "SESSION_LOG_BASELINE": str(baseline_file),
    }
    rendered_suite.write_text(
        render_placeholders((EVALS_DIR / suite_meta["path"]).read_text(encoding="utf-8"), values), encoding="utf-8"
    )

    timeout = args.agent_timeout if args.agent_timeout is not None else int(suite_meta.get("timeout_sec", 600))
    cmd = [str(gavel_bin), "--local", "--no-emoji", "--agent", args.agent, "--agent-timeout", str(timeout)]
    cmd += ["test", "--suite", str(rendered_suite)]

    env = os.environ.copy()
    if args.model and harness.get("model_env_var"):
        env[harness["model_env_var"]] = args.model

    sockets_before = list_matter_sim_sockets()
    print(f"\n=== Running suite '{suite_id}' with agent '{args.agent}' ===", flush=True)
    print(f"Workspace: {work_dir}\nCommand:   {' '.join(cmd)}", flush=True)
    try:
        proc = subprocess.run(cmd, cwd=suite_dir, env=env, check=False)
    finally:
        leaked = close_leaked_renode_sessions(sockets_before)
        if leaked:
            print(f"Cleaned up leaked Renode session(s): {', '.join(leaked)}")

    min_score = args.min_score if args.min_score is not None else suite_meta.get("min_score", 0.0)
    return evaluate_suite_result(suite_meta, proc.returncode, find_latest_result(suite_dir / "result"), min_score)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", default="cursor", help="Gavel agent harness (e.g. cursor, codex).")
    parser.add_argument("--suite", default="all", help="Suite ID from manifest.json, comma-separated list, or 'all'.")
    parser.add_argument("--gavel-bin", help="Explicit path to gavel binary.")
    parser.add_argument(
        "--install-gavel",
        action="store_true",
        help="Download gavel from SiliconLabsSoftware/gavel releases into agent_evals/out/bin/.",
    )
    parser.add_argument("--gavel-version", help="Optional release tag for --install-gavel (default: latest release).")
    parser.add_argument(
        "--check-only", action="store_true", help="Validate prerequisites and suite JSON without executing gavel."
    )
    parser.add_argument("--agent-timeout", type=int, help="Override per-prompt timeout in seconds.")
    parser.add_argument("--min-score", type=float, help="Override minimum required average score (0-10).")
    parser.add_argument("--model", help="Optional model override (harness model_env_var, e.g. CURSOR_MODEL).")
    parser.add_argument("--json-summary", help="Write aggregated run summary JSON to this path.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    suites = resolve_suites(manifest, args.suite)
    harness = manifest["harnesses"].get(args.agent)

    try:
        ensure_local_ai_config()
    except OSError as exc:
        print(f"WARNING: Could not seed ~/.silabs/gavel/ai-configuration.json: {exc}", file=sys.stderr)

    gavel_bin = install_gavel(args.gavel_version) if args.install_gavel else find_gavel_binary(args.gavel_bin)
    gavel_ver, gavel_err = check_gavel(gavel_bin)
    skills = resolve_skills(harness, suites)
    errors, warnings = run_preflight(args.agent, harness, suites, skills)
    if gavel_err:
        errors.insert(0, gavel_err)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    if errors:
        return 1

    print(
        f"Preflight OK: gavel={gavel_bin} ({gavel_ver}), agent={args.agent}, suites={[s['id'] for s in suites]}",
        flush=True,
    )
    for name, path in skills.items():
        print(f"  skill {name}: {path.parent}", flush=True)
    if args.check_only:
        return 0

    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + f"-{args.agent}"
    run_root = OUT_DIR / run_id
    results = [run_suite(gavel_bin, args, harness, suite_meta, run_root) for suite_meta in suites]

    md = format_markdown_summary(args.agent, results)
    print("\n" + md)

    if args.json_summary:
        out_json = Path(args.json_summary)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps({"agent": args.agent, "run_id": run_id, "results": results}, indent=2) + "\n", encoding="utf-8"
        )

    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
