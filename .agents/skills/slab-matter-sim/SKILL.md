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

1. Look for the requested app among the **top-level keys** of [demo_flows.yaml](../../../renode_integration/harness/demo_flows.yaml). Zero matching keys ends the request immediately. SDK examples, cluster definitions, and build artifacts cannot establish demo coverage.
2. Look for the **exact requested board ID** in the `board` field of `DEMO_TARGETS` in [renode_config.py](../../../renode_integration/harness/renode_config.py). Zero matching boards ends the request immediately, even when the app key matched. Reply that the requested board is outside the Renode demo matrix. Do not inspect or fetch a bundle to search for a platform REPL, check whether firmware could build, or use an ELF from another board.
3. Once both identifiers match, confirm they form a single-device entry in `matrix_include()`. An app with an `extra_app` requires a companion device.

Apply the first matching rule:

1. **Requested app absent, even on a listed board:** Report the unsupported app and end the request.
2. **Requested board absent, even for a listed app:** Report the unsupported board and end the request.
3. **Exact single-device row missing or unverified:** Report the missing match or ask for the missing identifier, then wait.
4. **Exact single-device row confirmed:** Proceed with the requested commissioning.

For any stop outcome, the next action is a reply to the user. Do not check or fetch the bundle, locate or build an ELF, or try another commissioning path. The matrix defines this skill’s support boundary for every harness mode, including `--interactive`. Even if a custom ELF might run, wait for the user to choose a supported target before setup.

## Prepare for commissioning

Enter this section only after an explicit commissioning request and a confirmed matrix match for the requested single-device app and board. State the matched IDs before checking the bundle, fetching artifacts, installing dependencies, building, or launching Renode.

Work from the Matter extension repository root. Resolve the built Thread application ELF for the matched app and board from the request or build context. Ask for the ELF if it is missing.

Use Python 3.11+ and the host prerequisites in the [Renode Quickstart](../../../renode_integration/README.md#quickstart). Check that the following are present under `renode_integration/out/bundle`:

- Executable `renode/renode`
- File `linux-booted-thread.save`
- Directory `test_lib`

If any are missing, run `python3 renode_integration/scripts/fetch_bundle.py` and recheck. Add `--pr <number>` when the user specifies PR artifacts. If the fetch succeeds and required files are still missing, report the missing paths and whether the fetcher found a host runtime. Refer to the [troubleshooting guide](../../../renode_integration/README.md#troubleshooting) before attempting launch.

If the fetcher reports a missing common artifact, it may have suppressed the registry error. Use `oras manifest fetch <package>:<tag>` with the GHCR package in `renode_integration/sim-manifest.json` and a common tag from the error to see the registry response. If GHCR requires authentication, ask the user to authenticate locally with `oras login ghcr.io` per the troubleshooting guide, then retry after they confirm.

Use an existing suitable Python environment or create a virtual environment if dependencies need installing. Check for the packages in the harness requirements and the bundled `test_lib`. Install missing dependencies using the same interpreter that will run the harness:

```sh
python3 -m pip install -r renode_integration/harness/requirements.txt
python3 -m pip install --no-deps -e renode_integration/out/bundle/test_lib
```

## Commission and control

Use `--interactive` only with the validated app’s ELF and its matched board. Start the following command for the explicit commissioning request in a persistent terminal that accepts input across tool calls. Substitute the selected Python interpreter and quote the ELF path.

```sh
python3 -u renode_integration/harness/renode_test.py \
  --board <board> --matter-elf "<path-to-elf>" --interactive
```

The harness uses the simulated hub's active Thread dataset to pair over BLE. Allow for the harness's commissioning timeout and wait for both `Device commissioned` and `hub>` before recording node `101`. If commissioning fails, report the harness error and wait for an explicit retry request.

For a requested control action, send `chip-tool` commands to the same `hub>` prompt. Use guest help (`chip-tool <cluster> <command> -h`) to discover unfamiliar arguments. Send one command at a time, read the guest UART output and its `__RC=<status>` line, and wait for the prompt before sending the next command. Help can return a nonzero status while still printing usage.

Keep the terminal session and node ID in context for follow-up requests. Send `exit` at `hub>` when the user asks to close the session. Clear the session reference when the process ends.
