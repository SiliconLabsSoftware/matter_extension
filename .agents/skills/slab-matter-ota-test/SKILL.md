---
name: slab-matter-ota-test
description: >-
  Run the Silicon Labs Matter OTA test end to end: flash a .s37 to the DUT, build GBL and OTA
  images, copy the .ota to the Matter Hub, run the OTA provider in the background, commission
  provider and DUT, write ACL, announce the provider, and check the DUT UART log. Reuses
  slab-matter-hub for SSH and chip-tool. Use when the user asks to test OTA, run an OTA
  update, or validate a .s37 OTA flow on a Silicon Labs Matter device.
---

# Matter OTA test (Silicon Labs)

Build on [slab-matter-hub](../slab-matter-hub/SKILL.md). Read it first. Its rules apply here:
no LAN scans, `hub.py check` before any hub command, transport rule, chip-tool `-h` discovery.

## Executor

Run from the matter_extension root. `<skill_dir>` is this folder.

```bash
python3 <skill_dir>/scripts/ota.py <subcommand> [args]
python3 <skill_dir>/../slab-matter-hub/scripts/hub.py <subcommand> [args]
```

`ota.py` imports `hub.py` from `slab-matter-hub`. Both must be in the same skills directory.

## Inputs

| Input | Required | Default |
|-------|----------|---------|
| Initial (flash) `.s37` path | yes | none |
| OTA `.s37` path (same image or second image?) | yes. Ask whether to reuse the initial image or use a separate second `.s37` created for OTA | none |
| DUT series | yes (2 or 3). Ask if unclear | none |
| OTA version number (`-vn`) | yes. Must be higher than the .s37 build version | none. Ask |
| OTA version string (`-vs`) | yes | none. Ask |
| Single or multi-image .ota | yes. Ask if not given | none |
| Vendor id | no | `0xFFF1` |
| Product id | no | `0x8005` |
| Serial port for UART | yes | none |
| Transport (Thread or Wi-Fi) | yes for DUT commissioning | see slab-matter-hub |

If the user gives a vendor or product id, use it. Otherwise use the defaults. Never infer the OTA version from the .s37.

## Base checks (before running any commands)

Complete these checks before flashing, building images, or changing hub state. Stop and ask the user if anything is missing or unexpected.

1. **Inputs complete:** Confirm all required inputs from the table above, plus whether to mass erase the DUT. Do not infer missing values.
2. **Local files:** Verify the initial `.s37`, OTA `.s37`, and the required OTA tool (`third_party/matter_sdk/src/app/ota_image_tool.py` or `third_party/matter_sdk/scripts/tools/silabs/ota/ota_multi_image_tool.py`) exist. For all series, confirm the GBL input is the app-only `.s37` (not `*_full.s37`). Confirm the flash image matches the device: Series 3 usually needs `*_full.s37`.
3. **Local tools and hardware:** Verify `commander` is available and sees the DUT debug adapter, and that the UART serial port exists and is not busy. (If `commander` or serial access fails with `Cannot connect to J-Link` or `Resource busy`, rerun outside the agent sandbox.)
4. **Hub and provider state:** Run `hub.py check` (if it fails, send stderr verbatim and stop) and `ota.py provider-status` to verify no stale `chip-ota-provider-app` or `chip-tool` process is running or holding port 5540. Ask the user before stopping a provider this skill did not start.

## Workflow

Node ids: provider 1, DUT 2. Pass them explicitly. Do not rely on `/tmp/last-node-id`.

1. **Run base checks.** Complete the checks above before proceeding.
2. **Flash DUT.** Ask the user if they want to mass erase the device first (and note that for Thread this also means recreating the Thread dataset on the Matter Hub).
   - If yes: run `ota.py flash --masserase --s37 <s37> [--serialno SN] [--device <part>]`, and for Thread also run `hub.py start-thread` before step 8.
   - If no: run `ota.py flash --s37 <s37> [--serialno SN] [--device <part>]`. Flashing without mass erase does not clear NVM3, so a previously commissioned DUT keeps its fabric and does not advertise BLE; factory reset the DUT (user action, button) before step 8 if its boot log shows `Fabric already commissioned`.
   - Series 3 usually needs the `*_full.s37` image and `--device SixG301`; the app-only .s37 fails on the QSPI region.
3. **Create GBL.** Ask if the OTA image should use the same `.s37` as the initial flash or a separate second `.s37` (if not already answered). Use the app `.s37` (not `*_full.s37`).
   - Series 2: `ota.py gbl --series 2 --s37 <ota_s37> --out ota/gbl/<name>.gbl`
   - Series 3: `ota.py gbl --series 3 --s37 <ota_s37> --out ota/gbl/<name>.gbl`
4. **Create OTA.** `ota.py ota --gbl <gbl> --out ota/ota/<name>.ota --ota-version <n> --ota-version-str "<s>" [--vendor-id ...] [--product-id ...] [--multi]`
5. **Upload.** `ota.py upload --file ota/ota/<name>.ota`. It prints the remote path, for example `/home/ubuntu/ota/<name>.ota`.
6. **Start provider (T1).** `ota.py provider-start --ota <remote path>`. It runs in the background and writes the PID to `/tmp/ota-provider.pid` and the log to `/tmp/ota-provider.log` on the hub.
7. **Commission provider (T2).** `hub.py chip-tool pairing onnetwork 1 20202021`
8. **Commission DUT.** Thread: `hub.py commission-thread --node-id 2`. Wi-Fi: `hub.py commission-wifi --node-id 2 --ssid <SSID> --password <PASS>`.
9. **Start UART capture in the background, before step 10.** Run `ota.py uart-capture --port <port> --seconds <N> --out <log> [--expected-version <n>]` as a background shell job so it sees the download and reboot.
10. **Write ACL on provider.** Run `hub.py chip-tool accesscontrol write acl -h` first, then:
    `hub.py chip-tool accesscontrol write acl '[{"fabricIndex": 1, "privilege": 5, "authMode": 2, "subjects": [112233], "targets": null}, {"fabricIndex": 1, "privilege": 3, "authMode": 2, "subjects": null, "targets": null}]' 1 0`
    Subject 112233 is chip-tool's default controller node id (`--commissioner-nodeid`). Verified with `-h` on the hub.
11. **Announce.** Argument order verified with `-h` on the hub (`ProviderNodeID VendorID AnnouncementReason Endpoint destination-id endpoint-id`). Run:
    `hub.py chip-tool otasoftwareupdaterequestor announce-otaprovider 1 0 0 0 2 0`
12. **Wait for capture to finish.** Check the captured UART log (`verify-log` or the capture output) as supporting evidence.
13. **Verify post-OTA version over Matter.** Run `hub.py chip-tool basicinformation read software-version 2 0` to confirm the DUT is back on the fabric and report its running `SoftwareVersion`.
14. **Review provider log.** `ota.py provider-log --lines 200` and check for `NotifyUpdateApplied` with the expected version.
15. **Stop provider.** `ota.py provider-stop`. This stops only the PID this skill started.

## Pass criteria

Primary verification (protocol-level, immune to UART drops):

1. **Provider log:** shows `NotifyUpdateApplied` after the DUT reboots (with the expected version when a second image is used).
2. **DUT Matter read:** `hub.py chip-tool basicinformation read software-version 2 0` succeeds after reboot and returns the expected `SoftwareVersion` (when a second image is used).

Supporting evidence (UART log, checked by `ota.py uart-capture` and `ota.py verify-log`, in this order):

1. `OTA image downloaded successfully`
2. A `Current Software Version: <n>` boot line after it, which shows the DUT rebooted.

These lines are common to the Silicon Labs platforms. Do not use `HandleApply` lines: their text differs per OTA processor and can be lost in the reset. Serial/VCOM boot bursts can also drop bytes and truncate `Current Software Version: <n>`; if that happens, rely on the Matter `software-version` read and provider `NotifyUpdateApplied` to decide pass/fail.

Version check: pass `--expected-version <n>` to `uart-capture` / `verify-log` when the OTA `.s37` is a second image built with version `<n>`. Omit it when the same image is reused, because the booted version does not change; the result then proves download and reboot only, not that the new image was installed. Always report the `software-version` read, the booted UART version (if captured), and any NOTE lines to the user.

Lines that do not decide pass or fail:
- `FetchNextData failed` appears after a successful download.
- `[error]` level appears on normal lines.

## Re-check a saved log

```bash
python3 <skill_dir>/scripts/ota.py verify-log --file <log> [--expected-version <n>]
```

Exit code 0 means PASS. Exit code 1 means FAIL, with the missing markers listed.

## Consent and safety

- Do not run `start-thread` or factory reset without explicit user consent (see slab-matter-hub).
- Do not scan the LAN to find the Pi.
- `provider-stop` acts only on the PID in `/tmp/ota-provider.pid`, and only if its command line contains `chip-ota-provider-app`.
- `uart-capture` needs a POSIX serial device (Linux or macOS). On Windows, capture the serial log another way and use `verify-log`.
- Never write into `third_party/` or autogen directories.

## Mapping from mattertool shorthand

The user may give `mattertool` commands. Map them as follows. Do not run `mattertool` over SSH (slab-matter-hub keeps it out of SSH sessions).

| Shorthand | Skill command |
|-----------|---------------|
| `mattertool pairing onnetwork 1 20202021` | `hub.py chip-tool pairing onnetwork 1 20202021` |
| `mattertool bleThread -n 2` | `hub.py commission-thread --node-id 2` |
| `mattertool accesscontrol write acl '<json>' 1 0` | `hub.py chip-tool accesscontrol write acl '<json>' 1 0` |
| `mattertool otasoftwareupdaterequestor announce-otaprovider 1 0 0 0 2 0` | `hub.py chip-tool otasoftwareupdaterequestor announce-otaprovider 1 0 0 0 2 0` |

## Known constraints

- The OTA format must match the firmware. A build with the multi-OTA processor (`m-ota` in the solution name, `OTAMultiImageProcessorImpl` in the build) needs `ota --multi`. A single-image `.ota` makes the DUT abort after the first block (BDX `StatusReport 0x5F` in the provider log). Use `provider-start --keep-state` when only the `.ota` changes.
- Allow at least 420 s for `uart-capture` (the default). The first QueryImage can take about 60 s to retry after a CASE timeout, and the 813-block transfer takes a few more minutes. A shorter capture ends before `OTA image downloaded successfully`.
- The provider log is a second check: the provider serves `ceil(size/1024)` BlockQuery responses, then logs `Stop polling for messages`.
- `provider-start` removes and uses its own KVS file (`/tmp/ota-provider.kvs`). The default `/tmp/chip_kvs` is shared with other chip apps on the hub and can hold an old fabric, which makes the provider skip commissionable advertising and `pairing onnetwork` time out.
- A provider already holding port 5540 makes `provider-start` fail. Use `ota.py provider-status` to find it, and `ota.py provider-stop --pid <pid>` (only stops a `chip-ota-provider-app` process). Ask the user before stopping a provider the skill did not start.
- `commander` and `uart-capture` need USB access. If they report `Cannot connect to J-Link` or `Resource busy`, rerun outside the agent sandbox.
- `uart-capture` output may contain NUL bytes. Use `grep -a` on saved logs.
- Remote paths are fixed in `ota.py`: `/home/ubuntu/ota` for uploads, `/home/ubuntu/connectedhomeip/out/ota-provider/chip-ota-provider-app` for the provider. Change them in `ota.py` if the hub image differs.
- Provider runs with `-f <ota> --KVS /tmp/ota-provider.kvs`. Add flags only if the hub needs them.
