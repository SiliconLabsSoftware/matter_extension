#!/usr/bin/env python3
"""
@file demo_readme.py
@brief Resolve post-commission Renode demo steps from marked Thread app READMEs.

Commands come from the ``<!-- renode-demo -->`` shell fence in
``slc/apps/<app>/thread/README.md``. Apps that have that marker are the demo set.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

_MARKER = "<!-- renode-demo -->"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_APPS_DIR = _REPO_ROOT / "slc" / "apps"
_OVERLAY_KEYS = ("uart", "expect", "expect_status", "value", "list", "extract", "retries", "skip_unless")

# Runner metadata that is not part of the published command list.
_COMPANIONS: dict[str, dict[str, Any]] = {
    "light_switch_app": {
        "extra_app": "lighting_app",
        "light_node": 102,
        "switch_node": 101,
        "overlays": (
            {
                "match": "onoff read on-off",
                "extract": {"onoff_before": r"OnOff:\s*(TRUE|FALSE)"},
            },
            {"match": "switch onoff toggle", "expect": r"(?m)^Done\r?$"},
            {
                "match": "onoff read on-off",
                "value": {"not_equals": "{onoff_before}"},
                "retries": 3,
            },
        ),
    },
}


def parse_demo_fence(readme_text: str) -> list[str]:
    """Return command lines from the single ``<!-- renode-demo -->`` fence."""
    lines = readme_text.splitlines()
    markers = [index for index, line in enumerate(lines) if line.strip() == _MARKER]
    if len(markers) != 1:
        raise ValueError(f"expected one {_MARKER}, found {len(markers)}")

    index = markers[0] + 1
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index >= len(lines) or lines[index].strip() != "```shell":
        raise ValueError("expected ```shell fence after renode-demo marker")

    commands: list[str] = []
    for line in lines[index + 1 :]:
        stripped = line.strip()
        if stripped == "```":
            if not commands:
                raise ValueError("renode-demo fence is empty")
            return commands
        if stripped and not stripped.startswith("#"):
            commands.append(stripped)
    raise ValueError("unclosed ```shell fence after renode-demo marker")


def demo_apps() -> tuple[str, ...]:
    """App directories whose Thread README marks a renode-demo fence."""
    apps = [
        readme.parents[1].name
        for readme in sorted(_APPS_DIR.glob("*/thread/README.md"))
        if any(line.strip() == _MARKER for line in readme.read_text(encoding="utf-8").splitlines())
    ]
    return tuple(apps)


def companion(app: str) -> dict[str, Any] | None:
    return _COMPANIONS.get(app)


EXTRA_DEMO_APP = {app: spec["extra_app"] for app, spec in _COMPANIONS.items()}


def _take_overlay(raw: str, pending: list[dict[str, Any]]) -> dict[str, Any]:
    if not pending or pending[0]["match"] not in raw:
        return {}
    overlay = pending.pop(0)
    return {key: overlay[key] for key in _OVERLAY_KEYS if key in overlay}


def resolve_demo_steps(app: str) -> list[dict[str, Any]]:
    """Build runner steps for a demo app from its Thread README."""
    path = _APPS_DIR / app / "thread" / "README.md"
    if not path.is_file():
        raise ValueError(f"README not found: {path}")

    spec = companion(app)
    pending = [dict(entry) for entry in (spec or {}).get("overlays", ())]
    steps: list[dict[str, Any]] = []
    for command in parse_demo_fence(path.read_text(encoding="utf-8")):
        step: dict[str, Any] = {"command": command, **_take_overlay(command, pending)}
        if not command.startswith("chip-tool "):
            step.setdefault("uart", "soc")
        steps.append(step)

    if pending:
        missed = ", ".join(entry["match"] for entry in pending)
        raise ValueError(f"{app}: overlays not matched in README: {missed}")
    return steps
