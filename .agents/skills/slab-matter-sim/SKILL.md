---
name: slab-matter-sim
description: Commission and control a simulated Silicon Labs Matter-over-Thread device in Renode. Use for pairing or chip-tool control of a Renode Matter device. Simulation supports Thread only.
---

# Matter over Thread in Renode

## Select the target and action

- Use this skill when the user identifies a Renode or simulated device or refers to an established Renode session. Physical devices on the Raspberry Pi Matter Hub use `slab-matter-hub`. If the target is unclear, ask whether it is physical or simulated before setup. A board name or an ELF can apply to either.
- If the user requests simulated Wi-Fi, explain that Renode supports Matter over Thread for this workflow and stop before setup.
- Commission only when the user explicitly asks to commission or pair. A launch-only request is outside this workflow. For a control request, use the commissioned session already established for that target. If none is available, explain that commissioning is required and wait for the user to request it.

## Prepare for commissioning

Work from the Matter extension repository root. Resolve the built Thread application ELF and its matching board from the request or build context. Ask for any missing input before starting a session.

Official support is limited to app and board combinations in the [Renode demo test matrix](../../../renode_integration/harness/renode_config.py). Before checking the bundle or launching Renode, match the requested app and board to a row from `matrix_include()`. It takes its apps from [demo_flows.yaml](../../../renode_integration/harness/demo_flows.yaml) and its boards from `DEMO_TARGETS`.

If there is no matching row, tell the user which app or board falls outside official support and stop before fetching or commissioning. If the app is in the matrix, offer a supported board for that app. If the app is absent, offer a supported app and board combination, keeping the requested board if the matrix covers it. Wait for the user to choose a supported target. For a matrix entry with an `extra-app`, official coverage applies to the demo configuration with both apps.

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

Start the following command only for the explicit commissioning request. Use a persistent terminal that accepts input across tool calls. Substitute the selected Python interpreter and quote the ELF path.

```sh
python3 -u renode_integration/harness/renode_test.py \
  --board <board> --matter-elf "<path-to-elf>" --interactive
```

The harness uses the simulated hub's active Thread dataset to pair over BLE. Allow for the harness's commissioning timeout and wait for both `Device commissioned` and `hub>` before recording node `101`. If commissioning fails, report the harness error and wait for an explicit retry request.

For a requested control action, send `chip-tool` commands to the same `hub>` prompt. Use guest help (`chip-tool <cluster> <command> -h`) to discover unfamiliar arguments. Send one command at a time, read the guest UART output and its `__RC=<status>` line, and wait for the prompt before sending the next command. Help can return a nonzero status while still printing usage.

Keep the terminal session and node ID in context for follow-up requests. Send `exit` at `hub>` when the user asks to close the session. Clear the session reference when the process ends.
