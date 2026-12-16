---
name: slab-matter-sim
description: Commission and control simulated Matter-over-Thread devices in Renode. Use only when the user asks for Renode or simulation, or the conversation already established a Renode target. A board, app, or ELF alone does not imply simulation. If the request does not say physical hardware or simulation, ask the user which one and run nothing until they answer. Once simulation is chosen, run this skill's `check` command before any other action. The demo matrix is read-only, so never edit it or create Renode platforms to make a target pass.
---

# Matter over Thread in Renode

## Resolve physical hardware versus simulation first

Use the user's request and the conversation about this device to identify the intended environment. A board ID, app name, or firmware ELF can describe either environment.

- **Ambiguous:** Ask “Do you want to commission this app on physical hardware or in the Renode simulator?” and wait for the answer. This question is the entire next action. A request such as "commission brd4187c lighting app" is ambiguous. The `check` command, project discovery, bundle fetches, and hub connections all wait until the user chooses.
- **Physical hardware:** Use the physical commissioning workflow (`slab-matter-hub` for a Raspberry Pi Matter Hub).
- **Renode:** Continue below when the user requests simulation or refers to an already established Renode target.

Commission only when the user explicitly asks to commission or pair. A launch-only request is outside this workflow. For a control request, use the commissioned session already established for that target. If none is available, explain that commissioning is required and wait for the user to request it.

## Validate the requested target before setup

**Simulation supports only Matter over Thread.** If the request specifies Matter over Wi-Fi or another unsupported protocol, explain the limitation and stop before setup.

Take the app and board from the request or the conversation. The app ID is its directory name under `slc/apps`. Normalize spelling only, for example "lighting app" to `lighting_app`, "zigbee light" to `zigbee_light`, or "BRD4407A" to `brd4407a`. Never map the request to a similar app. Ask the user if either identifier is missing or ambiguous.

Then run this from the repository root as the first and only command of the validation step. It needs only the Python standard library, so no environment setup comes before it:

```sh
python3 .agents/skills/slab-matter-sim/scripts/session.py check --app <app> --board <board>
```

The check accepts a single-device app whose `slc/apps/<app>/thread/README.md` has the `<!-- renode-demo -->` marker ([demo_readme.py](../../../renode_integration/harness/demo_readme.py)), on a board in `DEMO_TARGETS` ([renode_config.py](../../../renode_integration/harness/renode_config.py)).

- **Nonzero exit:** Relay the message to the user and end the turn. The target is unsupported even if a built ELF for it exists under `out/`, the app runs over Thread, or the board has a Renode platform. Do not list builds, check or fetch the bundle, install dependencies, or substitute another app or board. Never edit `renode_config.py`, `demo_readme.py`, or app READMEs, and never create or modify REPL or bundle files, to make the check pass. Adding a target to the demo matrix or creating a board platform (for example with `renode-custom-hardware`) is separate engineering work outside this skill. Mention it only as what support would require, and start it only if the user asks for it in a separate request. Wait for the user to choose a supported target.
- **Exit 0:** Continue below.

The check defines this skill's support boundary for every harness mode, including `--interactive`.

## Prepare for commissioning

Enter this section only after an explicit commissioning request and a passing `check` for the requested app and board.

Work from the Matter extension repository root. Resolve the built Thread application ELF for the matched app and board from the request or build context. Ask for the ELF if it is missing.

Check whether `renode_integration/out` exists before fetching anything. **If it exists, skip the bundle fetch**. Only if `renode_integration/out` is absent, run `python3 renode_integration/scripts/fetch_bundle.py`. Add `--pr <number>` to that fetch when the user specifies PR artifacts.

Use Python 3.11+ and the host prerequisites in the [Renode Quickstart](../../../renode_integration/README.md#quickstart). Verify the following under `renode_integration/out/bundle` before launch:

- Executable `renode/renode`
- File `linux-booted-thread.save`
- Directory `test_lib`

If any are missing, stop and report the missing paths. Missing files inside an existing output directory do not trigger a fetch. See the [troubleshooting guide](../../../renode_integration/README.md#troubleshooting).

If a fetch reports a missing common artifact, it may have suppressed the registry error. Use `oras manifest fetch <package>:<tag>` with the GHCR package in `renode_integration/sim-manifest.json` and a common tag from the error to see the registry response. If GHCR requires authentication, ask the user to authenticate locally with `oras login ghcr.io` per the troubleshooting guide. Recheck the output directory before any retry.

Use an existing suitable Python environment or create a virtual environment if dependencies need installing. Check for the packages in the harness requirements and the bundled `test_lib`. Install missing dependencies using the same interpreter that will run the harness:

```sh
python3 -m pip install -r renode_integration/harness/requirements.txt
python3 -m pip install --no-deps -e renode_integration/out/bundle/test_lib
```

## Commission and control

Use [session.py](scripts/session.py) from the repository root with the harness Python environment. After target validation and setup, run:

```sh
python3 .agents/skills/slab-matter-sim/scripts/session.py commission --app <matched-app> --board <matched-board> --elf "<path-to-elf>"
```

The wrapper repeats the target check, starts a dedicated session, calls the harness's single-device commissioning helper, and returns as soon as pairing succeeds or fails. Run the commissioning command in the agent’s visible terminal with live output enabled. The wrapper streams the harness log to stdout while it waits for the pairing result. Report the result, the commissioning evidence printed by the wrapper, and the full session log path. Save the returned session socket path and node ID for follow-ups. On failure, report the error and wait for an explicit retry request.

For every control request, use the same interpreter and wrapper. Pass the saved session path after the subcommand. The wrapper owns the guest UART and waits for each guest command's return code. Use this interface for all commands across turns. No terminal attachment, TCP console, sleep interval, or log polling is needed.

1. Discover commands in the running guest. Use `chip-tool <session> -h` for available clusters, `chip-tool <session> <cluster> -h` for available commands, and `chip-tool <session> <cluster> <command> -h` for its arguments before execution. Inspect usage even if help returns nonzero.
2. Run the single command that expresses the user's intent. For “toggle the light,” if guest help lists `onoff toggle` and confirms its arguments, run `chip-tool <session> onoff toggle <node> <endpoint>` once. A read followed by an on/off write can race another controller. If the requested action has no direct command, explain that before attempting a substitute.
3. Report the guest result and retain the session. If the connection is lost before a result arrives, report the outcome as unknown and avoid replaying the action.

Only on a request to close, run `python3 .agents/skills/slab-matter-sim/scripts/session.py close <session>`. Clear the saved handle when the session ends.
