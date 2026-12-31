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

## Optional BLE proxy

The optional `ble_proxy` capability (API v1) is disabled by default for new and existing installations. Configure it from Home Assistant under **Settings → Devices & services → Bluadio → Configure**:

- Per-adapter roles: `audio_only` (default), `ble_only`, `dual` (experimental), or `disabled`.
- **Scan mode** defaults to **Automatic**. It listens passively and switches to active scanning when Home Assistant requests it. Without passive support it stays active. **Active** requests extra data. **Passive** listens only, may miss details and requires BlueZ advertisement monitor support.
- Update both the service and integration, then enable **Allow connections to all BLE devices** for GATT without address registration. Leave it off for advertisements only. Set **Connection slots** to 1–8 per adapter (default 1). Multiple connections are experimental. Reduce to 1 if playback stalls. Upgrading alone keeps legacy restrictions. Choose whether to allow all when saving settings again. Dual-mode devices and OS bonds owned by other apps remain protected.
- Turning the option off, unplugging the adapter, or losing the BLE event stream past the 15-second grace period cleans up only service-owned BLE scans, subscriptions, and slots while leaving A2DP audio and OS pairings intact.
- Revoking the token (`bluadio revoke` or `DELETE /v1/session`) ends the controller session: it immediately cleans up service-owned BLE work and stops active audio playback leases, while preserving speaker registrations, other apps' connections, and existing OS pairings.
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
