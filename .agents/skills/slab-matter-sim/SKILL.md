---
name: slab-matter-sim
description: Commission and control simulated Matter-over-Thread devices in Renode. If a commissioning request leaves physical hardware versus simulation unclear, ask the user before any discovery or setup. Renode supports only Thread targets in the current demo matrix.
---

# Matter over Thread in Renode

## Resolve physical hardware versus simulation first

Use the user's request and the conversation about this device to identify the intended environment. A board ID, app name, or firmware ELF can describe either environment.

- **Ambiguous:** Ask “Do you want to commission this app on physical hardware or in the Renode simulator?” and wait for the answer. This question is the entire next action. Project discovery, matrix checks, bundle fetches, and hub connections all wait until the user chooses.
- **Physical hardware:** Use the physical commissioning workflow (`slab-matter-hub` for a Raspberry Pi Matter Hub).
- **Renode:** Continue below when the user requests simulation or refers to an already established Renode target.

Commission only when the user explicitly asks to commission or pair. A launch-only request is outside this workflow. For a control request, use the commissioned session already established for that target. If none is available, explain that commissioning is required and wait for the user to request it.

## Validate the requested target before setup

**Simulation supports only Matter over Thread.** If the request specifies Matter over Wi-Fi or another unsupported protocol, explain the limitation and stop before setup, even if the app and board are listed. For Thread requests, finish the read-only app and board checks below before starting setup.

During validation, limit file reads and searches to the two matrix sources below. Use the app and board supplied in the request or already established in the conversation. Normalize spelling only (for example, spaces to underscores in an app ID). Ask the user if an identifier or protocol is ambiguous.

1. Check that `slc/apps/<app>/thread/README.md` exists and contains a line that is exactly `<!-- renode-demo -->`. [demo_readme.py](../../../renode_integration/harness/demo_readme.py) defines the demo apps this way. A missing README or marker ends the request immediately. SDK examples, cluster definitions, and build artifacts cannot establish demo coverage.
2. Look for the **exact requested board ID** in the `board` field of `DEMO_TARGETS` in [renode_config.py](../../../renode_integration/harness/renode_config.py). Zero matching boards ends the request immediately, even when the app matched. Reply that the requested board is outside the Renode demo matrix. Do not inspect or fetch a bundle to search for a platform REPL, check whether firmware could build, or use an ELF from another board.
3. Once both identifiers match, confirm they form a single-device entry in `matrix_include()`. An app listed in `_COMPANIONS` in demo_readme.py requires a companion device.

Apply the first matching rule:

1. **Requested app absent, even on a listed board:** Report the unsupported app and end the request.
2. **Requested board absent, even for a listed app:** Report the unsupported board and end the request.
3. **Exact single-device row missing or unverified:** Report the missing match or ask for the missing identifier, then wait.
4. **Exact single-device row confirmed:** Proceed with the requested commissioning.

For any stop outcome, the next action is a reply to the user. Do not check or fetch the bundle, locate or build an ELF, or try another commissioning path. The matrix defines this skill’s support boundary for every harness mode, including `--interactive`. Even if a custom ELF might run, wait for the user to choose a supported target before setup.

## Prepare for commissioning

Enter this section only after an explicit commissioning request and a confirmed matrix match for the requested single-device app and board. State the matched IDs before checking the bundle, fetching artifacts, installing dependencies, building, or launching Renode.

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

The wrapper rejects app and board pairs outside the single-device rows of `matrix_include()`, starts a dedicated session, calls the harness's single-device commissioning helper, and returns as soon as pairing succeeds or fails. Run the commissioning command in the agent’s visible terminal with live output enabled. The wrapper streams the harness log to stdout while it waits for the pairing result. Report the result, the commissioning evidence printed by the wrapper, and the full session log path. Save the returned session socket path and node ID for follow-ups. On failure, report the error and wait for an explicit retry request.

For every control request, use the same interpreter and wrapper. Pass the saved session path after the subcommand. The wrapper owns the guest UART and waits for each guest command's return code. Use this interface for all commands across turns. No terminal attachment, TCP console, sleep interval, or log polling is needed.

1. Discover commands in the running guest. Use `chip-tool <session> -h` for available clusters, `chip-tool <session> <cluster> -h` for available commands, and `chip-tool <session> <cluster> <command> -h` for its arguments before execution. Inspect usage even if help returns nonzero.
2. Run the single command that expresses the user's intent. For “toggle the light,” if guest help lists `onoff toggle` and confirms its arguments, run `chip-tool <session> onoff toggle <node> <endpoint>` once. A read followed by an on/off write can race another controller. If the requested action has no direct command, explain that before attempting a substitute.
3. Report the guest result and retain the session. If the connection is lost before a result arrives, report the outcome as unknown and avoid replaying the action.

Only on a request to close, run `python3 .agents/skills/slab-matter-sim/scripts/session.py close <session>`. Clear the saved handle when the session ends.
