# Matter Agentic Skill Evaluations (Gavel)

Local evaluation suites for end-to-end Matter development using Silicon Labs agent skills, driven by [SiliconLabsSoftware/gavel](https://github.com/SiliconLabsSoftware/gavel).

Suites run against the skills installed on your machine: the in-repo `.agents/skills` (for example `slab-matter-sim`, `slab-matter-hub`) take precedence, and the remaining AI SDK skills (for example `slab-project-generate`, `slab-zap`, `slab-sdm-hardware`) come from your local skills registry (`~/.cursor/skills` or `~/.codex/skills`, installed via Simplicity Installer / SLT).

## Layout

- `manifest.json`: Declarative registry of harnesses (`cursor`, `codex`, with their `skills_dir`) and benchmark suites (with their `required_skills`).
- `run_evals.py`: Python 3 (stdlib-only) runner. Handles preflight checks (including resolving each required skill), ephemeral workspace creation under `agent_evals/out/`, Gavel invocation, Renode session cleanup, result gating, and Markdown summary generation.
- `scripts/verify_e2e.py`: Deterministic assertions for `.slcp`, `.zap`, built ELF, and Renode session logs.
- `suites/matter-e2e-renode.json`: End-to-end Matter-over-Thread workflow (`lighting_app` on `brd4187c`): SLC generate, SLC component add (`matter_fixed_label`), ZAP cluster enable (`Fixed Label` via `zap-cli`), firmware build, and Renode commission/control via `.agents/skills/slab-matter-sim`.
- `suites/matter-physical-guardrails.json`: Non-hardware routing and guardrail checks for ambiguous hardware vs. simulation requests, unconfigured `slab-matter-hub`, `slab-sdm-hardware` flashing rules, and unsupported Renode targets.

## Prerequisites

1. **Gavel**: Download the latest release for your OS/architecture from [SiliconLabsSoftware/gavel releases](https://github.com/SiliconLabsSoftware/gavel/releases) and place `gavel` on `PATH` (or pass `--gavel-bin /path/to/gavel`, or run `--install-gavel`).
2. **Cursor CLI (`agent`)** for `--agent cursor`: Authenticated via `agent login` or `CURSOR_API_KEY` (optional `CURSOR_MODEL`, or `--model`).
3. **Codex CLI** for `--agent codex`: Node.js/`npx` with `@openai/codex` and `OPENAI_API_KEY` (or local Codex CLI login).
4. **Silicon Labs AI SDK skills** installed in the harness skills registry (see `required_skills` in `manifest.json`), plus `slc` and `zap-cli` for `matter-e2e-renode`.
5. **Renode bundle** under `renode_integration/out/bundle` for `matter-e2e-renode` (see `renode_integration/README.md`).

## Running

Check prerequisites and print where each required skill resolves from, without invoking any LLM:

```sh
python3 agent_evals/run_evals.py --check-only --agent cursor --suite all
```

Run the guardrail suite on Cursor:

```sh
python3 agent_evals/run_evals.py --agent cursor --suite matter-physical-guardrails
```

Run the full end-to-end Matter workflow on Cursor:

```sh
python3 agent_evals/run_evals.py --agent cursor --suite matter-e2e-renode
```

Results and agent logs are written under `agent_evals/out/<run-id>/<suite-id>/result/` and `agent-logs/`. The exit code is non-zero if any suite fails its assertions or `min_score`.

## Extending Suites and Harnesses

- **Add a new suite**: Create a Gavel JSON file under `agent_evals/suites/` and add an entry to `suites` in `agent_evals/manifest.json`, listing the skills it depends on in `required_skills`. Supported template placeholders in suite JSON are `{{REPO_ROOT}}`, `{{WORK_DIR}}`, `{{LOG_DIR}}`, and `{{SESSION_LOG_BASELINE}}`.
- **Add a new harness** (for example `claude` once upstream `SiliconLabsSoftware/ai-go` enables `ClaudeAgent.Prompt`): Add an entry under `harnesses` in `agent_evals/manifest.json` (`binary`, `env_var`, optional `model_env_var`, `skills_dir`).

## Future: CI

CI is intentionally not wired yet. Public GitHub-hosted runners cannot reach the internal SLT/Artifactory feeds that distribute the in-development AI SDK skills, so a CI job would test a different (or missing) skill set than local runs. Once those skills are available from a runner-reachable source (for example a staging job that mirrors them to GitHub/GHCR) and the Matter-team token budget is allocated, a workflow can install them into the harness `skills_dir` and invoke `run_evals.py` unchanged.
