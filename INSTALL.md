# Bluadio on Linux

[Quick start](README.md)

- **Packages:** Bluadio needs `openssl`, `bluez`, `pipewire`, `pipewire-bin`, `wireplumber`, `libspa-0.2-bluetooth` and `mpv`. The script lists missing ones and asks before installing them with sudo. After installing audio packages it asks you to sign in again and paste the same line.
- **Startup without login:** It asks once before enabling linger. This lets all this account’s user services run before login.
- **Bluetooth:** If Bluetooth is blocked, the script lifts the block without asking, with sudo if needed. The service turns the adapter on when it starts and when you search for speakers, unless another adapter is on.

Installation creates a user service, startup link and CLI. It leaves the firewall, default output and existing Bluetooth bonds unchanged. The service listens on all IPv4 interfaces on TCP 8787. Use it only on a trusted LAN and keep the port off the internet.

Without a terminal the script only prints the package command. Use `| sh -s -- install --enable-linger` to approve startup without login in advance.

## Build from source

In a trusted checkout, install uv and binutils, prepare the packages listed above and run from the project root:

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

Resolve anything `preflight` reports, then run `./dist/bluadio install`.

## Check a speaker without Home Assistant

Put the speaker in pairing mode and run these on the device. Use the name or the five characters shown before it.

| Command | Purpose |
|---|---|
| `~/.local/bin/bluadio scan` | Search for speakers |
| `~/.local/bin/bluadio pair "NAME"` | Pair |
| `~/.local/bin/bluadio test "NAME"` | Connect, play three notes and disconnect |
| `~/.local/bin/bluadio play "NAME" music.mp3` | Play a file or URL. `p` pauses, `+` and `-` set the volume, `m` mutes, `q` stops |
| `~/.local/bin/bluadio connect "NAME"` | Stay connected until Ctrl+C |
| `~/.local/bin/bluadio speakers` | List paired speakers |
| `~/.local/bin/bluadio stop` | Stop these commands in every terminal |
| `~/.local/bin/bluadio remove "NAME"` | Forget the pairing |
| `~/.local/bin/bluadio logs -f` | Follow the log. `--bluetooth` adds the system Bluetooth log |
| `~/.local/bin/bluadio monitor` | Show Bluetooth and speaker events live |
| `~/.local/bin/bluadio history` | Show recent Home Assistant requests and errors |
| `~/.local/bin/bluadio debug` | Print one report to share. It hides speaker names and most of each address |

Playback ends when the terminal closes. While Home Assistant uses the adapter these commands answer `busy`, and the other way round. To use the speaker in Home Assistant, approve it there too. Files must be outside `/tmp`.

## Bluetooth diagnostics

During playback, check `a2dp_delay` in `bluadio doctor`. Reporting is `available` if BlueZ exposed a Delay value and `unknown` if unconfirmed. An empty list means no output transport was observed. `initial_ms` and `current_ms` show the first observed and current reported values. A missing value is `null`, distinct from zero. Each transport retains its last 16 `changes` with Unix time in seconds, delay in ms and transport state. The last four closed transports remain available until service restart. Watch new `bluetooth.delay` events with `bluadio monitor`. This neither measures acoustic latency nor adjusts playback.

### Check the headset and device volume

Run this as the service user. The command reads state without connecting a device, changing gain or opening the microphone. The full report includes server addresses. Extract only the Bluetooth section before sharing it.

```sh
~/.local/bin/bluadio doctor | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps(d.get("bluetooth_diagnostics"), indent=2))'
```

- If the result is `null`, check the running version with `bluadio status` and update to a build that includes these checks.
- In `tools`, `pw_dump` is needed to inspect routes, `wpctl` to change profiles and `pw_cat` to capture audio. Check PipeWire, WirePlumber and the service search path for missing tools. If `graph_available` is false, run `systemctl --user status pipewire wireplumber` as the same user. A `null` readiness value means unknown.
- `device_count` counts registrations. The `devices` list is anonymous. Its order does not identify a device. If `devices_truncated` is true, only a subset is shown. Change one device at a time to compare results. Use the authenticated client's `GET /v1/devices` to choose the actual target.

#### Volume check

1. Follow [Bluetooth device volume](README.md#bluetooth-device-volume). Play quietly through the approved speaker. Check `volume.enabled` for AVRCP consent. If `transport_eligible` is false, check for one active A2DP transport reporting volume. It may be unavailable before playback or while paused.
2. When `observed_volume_available` is true, press a physical volume button once and check again. `observed_raw_volume` ranges from 0 to 127, including zero. Keep using MPV if no reading is available.
3. With the `device_volume` capability and `avrcp_volume.write_enabled` on the device, select device control at its current level. Verify that `volume_axis` changes to `device` without changing loudness. Lower it one step in the next command and check the actual reading. Use a new request ID and increasing sequence for each command. Never turn an echo into a new command.
4. On `volume_axis_locked`, read both levels again. For `volume_changed` or `outcome_unknown`, refresh device state and avoid automatic retries. Use the current MPV level to select MPV again.

#### Microphone and recovery check

1. Follow [Listen and speak on one headset](README.md#listen-and-speak-on-one-headset). Check `connected`, `headset.switching_enabled` and `input_enabled`. Before switching, expect `profile` to be `a2dp` with `output_ready` true. Check `input_ready` after switching to HFP.
2. Pause playback in the owning client and wait for lease release. With consent, request a five-second capture. On `busy`, wait for playback or capture to finish. Leave other clients connected.
3. Within ten seconds, open `/v1/audio-input/sessions/{session_id}/stream` over WSS using the existing authorization header and `X-Bluadio-Stream-Token`. Keep tokens out of URLs. Check for `headset.profile` of `hfp` and `input_ready` true. Verify receipt separately from `capture_state`. Expect 640 bytes per 20 ms frame. Check length only and discard audio. Keep credentials out of logs.
4. Send `DELETE /v1/audio-input/sessions/{session_id}` or wait for expiry. Check that `capture_state` and `transition` return to `idle` and the original output is ready. Stop testing if playback resumes by itself or audio reaches a different output.
5. If `recovery_required` is true, reconnect the original headset and confirm capture has ended. Request output recovery with a new request ID only in `restore_failed`. If the response is lost, read the state first. Replace the identifiers in the [API examples](tests/fixtures/v1.json) with the current connection values.

## Optional BLE proxy

The optional `ble_proxy` capability (API v1) is disabled by default for new and existing installations. Configure it from Home Assistant under **Settings → Devices & services → Bluadio → Configure**:

- Per-adapter roles: `audio_only` (default), `ble_only`, `dual` (experimental), or `disabled`.
- **Scan mode** defaults to **Automatic**. It listens passively and switches to active scanning when Home Assistant requests it. Without passive support it stays active. **Active** requests extra data. **Passive** listens only, may miss details and requires BlueZ advertisement monitor support.
- Update both the service and integration, then enable **Allow connections to all BLE devices** for GATT without address registration. Leave it off for advertisements only. Set **Connection slots** to 1–8 per adapter (default 1). Multiple connections are experimental. Reduce to 1 if playback stalls. Upgrading alone keeps legacy restrictions. Choose whether to allow all when saving settings again. Dual-mode devices and OS bonds owned by other apps remain protected.
- Turning the option off, unplugging the adapter, or losing the BLE event stream past the 15-second grace period cleans up only service-owned BLE scans, subscriptions, and slots while leaving A2DP audio and OS pairings intact.
- Revoking the token (`bluadio revoke` or `DELETE /v1/session`) ends the controller session: it immediately cleans up service-owned BLE work and stops active audio playback leases, while preserving speaker registrations, other apps' connections, and existing OS pairings.
- If BlueZ returns `InProgress` during active scanning, Bluadio tries once to release its own discovery session. If `outcome_unknown` persists after the next refresh, stop playback and run `systemctl --user restart bluadio.service`. Keep existing pairings.
- Raw BLE addresses, advertisement payloads, GATT values, and tokens are excluded from API state, diagnostics, and logs.

## Maintenance

Stop playback first. Then install the update from its entity in Home Assistant, or on the host:

```sh
~/.local/bin/bluadio update --check
~/.local/bin/bluadio update
```

`~/.local/bin/bluadio rollback` returns to the previous installed version. Preserve data and state directories if recovery fails.

If you see `update_unavailable` on a build without a release channel, stop playback, run `~/.local/bin/bluadio uninstall --keep-data` and reinstall. Use **Reconfigure** in Home Assistant with the new fingerprint and code.

## Removal

Remove the proxy from Home Assistant first.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

`~/.local/bin/bluadio uninstall` does the same. Add `--keep-data` to either to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

## Assist during playback

Use hass-bluadio 0.12.0 with Bluadio 0.14.1 for same-headset Assist during playback. Allow microphone capture and profile switching only on an approved headset. The controller can suspend a fully received, seekable track up to 8 MiB when the service reports `finite_headset_resume` and the track is ready. Only a previously playing track can resume after confirmed output recovery and a successful response. Pause, stop or a changed connection cancels automatic resumption. For other sources, stop playback first. On failure check `bluadio doctor`, reconnect the original headset and check its state before requesting recovery. Never repeat an unconfirmed command.
