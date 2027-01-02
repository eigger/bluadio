# Bluadio

[![CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eigger/bluadio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/eigger/bluadio)](https://github.com/eigger/bluadio/releases)
[![Python](https://img.shields.io/badge/python-%3E%3D3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/github/license/eigger/bluadio)](https://github.com/eigger/bluadio/blob/main/LICENSE)

Play Home Assistant media on Bluetooth speakers or wired outputs through a Linux host.

**English** · [한국어](README.ko.md)

During development, update the Bluadio service first, then the Home Assistant integration. This guide covers current features. Version-specific compatibility and migration guidance will start with the first stable release.

## Requirements

- A 64-bit ARM (arm64) or Intel/AMD (amd64) host with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Physical speakers have not yet been tested on amd64. On Debian 12 (bookworm) the installer stops without changes.
- A wired output or a Classic Bluetooth adapter with an A2DP speaker.
- Ethernet is recommended. Boards such as the Raspberry Pi use one chip for Wi-Fi and Bluetooth, so playback over Wi-Fi can stall or stop. If you must use Wi-Fi, prefer 5 GHz.
- Home Assistant 2026.8.0 or newer with the [Bluadio integration](https://github.com/eigger/hass-bluadio).

## First run

Sign in over SSH as the audio user, not root, and paste one line:

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

Approve missing packages and startup without login when prompted. If audio packages were installed, sign in again and repeat the command. The installer unblocks Bluetooth and the service can power on the adapter.

Keep TCP port 8787 on a trusted LAN. Bluadio listens on all IPv4 interfaces.

## Connect Home Assistant

1. [Install the integration](https://github.com/eigger/hass-bluadio/blob/main/README.md#installation) through HACS and restart Home Assistant. Set an internal URL the host can reach.
2. Under **Settings → Devices & services**, add Bluadio. Verify the HTTPS address and SHA-256 fingerprint against the terminal and enter the one-time code.
3. Select **Add speaker**, choose a Bluetooth speaker or a wired output (USB DAC, AUX or HDMI) and select **Create**.
4. Lower the volume and select the player and a file in **Media**.

Codes expire after ten minutes. Run `~/.local/bin/bluadio enroll` for a new one. If the fingerprint changes, stop and verify it on the host. Use `~/.local/bin/bluadio revoke` to revoke access, then enroll again.

[Playback and audio settings](https://github.com/eigger/hass-bluadio/blob/main/GUIDE.md) · [Host setup and CLI](INSTALL.md)

## Listen and speak on one headset

Use a headset with A2DP output and an HFP/HSP microphone. The host needs PipeWire and WirePlumber. The adapter is reserved during the transition and capture.

1. Register the device or use `PUT /v1/devices/{id}/config` from an integration client. Keep the existing features, include `audio_output` and `audio_input`, and set `same_headset_switching` to `true`. For an update, send a fresh `request_id`, a higher `config_revision`, and the current `reconnect_policy`.
2. Pause playback and release the output lease. Send a fresh `request_id`, `device_id`, `same_headset: true`, and `pause_confirmed: true` to `POST /v1/audio-input/sessions`. Confirming the pause alone does not release an active lease.
3. After capture ends, check `output_ready`. If recovery fails, reconnect the original headset and send a fresh `request_id` to `POST /v1/devices/{id}/restore-output` while the state is `restore_failed`. This lease-release procedure requires manual playback.

To turn switching off, end capture and set `same_headset_switching` to `false` in the device configuration. Pairing is preserved.

## Bluetooth device volume

Volume commands use MPV by default. To change the speaker’s own level, enable AVRCP on the registered device. During playback, check for `device_volume` in `GET /v1/state` and `avrcp_volume.write_enabled` on the device. Start low because the speaker may retain this level.

On the current playback lease, send `volume_set` with `args` such as `{"volume_axis":"device","volume":0.1,"connection_epoch":"current connection value"}`. First select the device by sending its current `avrcp_volume.volume` in place of the example value. This selection leaves both gains unchanged. Wait for success before sending a new level with the same axis and epoch. To return to MPV, send the current `speaker.volume` with `volume_axis` omitted, then adjust it on the next command. A different level during selection returns `volume_axis_locked`. Mute stays unchanged. After a `202` response, check `command.finished` and the device state. If the outcome is unknown, refresh the state before taking any further action.

[Check the headset and device volume](INSTALL.md#check-the-headset-and-device-volume)

## Recovery and removal

- Run `~/.local/bin/bluadio status` and `~/.local/bin/bluadio doctor`. For startup failures run `~/.local/bin/bluadio logs`.
- Retry an interrupted install with the same line or binary.
- If playback stops, check speaker power, the selected route and PipeWire before retrying. The default output is never a fallback.

## Optional Bluetooth proxy (experimental)

Bluadio includes an optional Home Assistant BLE proxy (`ble_proxy`, API v1) that stays **off by default** for both new and existing installations. When enabled from Home Assistant integration options, it uses a separate D-Bus connection (BlueZ) to forward BLE advertisements and optional GATT connections without address registration (1–8 slots per adapter, default 1) without touching Classic audio discovery. Dual-mode combinations remain unverified and experimental; disable the option in Home Assistant at any time to restore audio-only behavior without restarting playback.

Stop playback and remove this proxy from Home Assistant before uninstalling.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

`~/.local/bin/bluadio uninstall` does the same. Add `--keep-data` to either to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

[Development and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [Third-party software](THIRD_PARTY.md) · [MIT License](LICENSE)

## Assist during playback

If the connection drops during microphone setup, reconnect the original proxy and let the integration check the request. Services advertising `audio_input_cancel_missing` allow the integration to block a delayed request that never arrived. This does not cancel a request already in progress. If recovery stalls, check both versions and the original device’s output state.

For Assist during playback on the same headset, allow microphone capture and profile switching separately on that headset. The controller can suspend a fully received, seekable track up to 8 MiB when the service reports `finite_headset_resume` and the track is ready. Only a previously playing track can resume after confirmed output recovery and a successful response. Pause, stop or a changed connection cancels automatic resumption. For other sources, stop playback first. On failure check `bluadio doctor`, reconnect the original headset and check its state before requesting recovery. Never repeat an unconfirmed command.

### Bluetooth HID

Saving a new input device enables standard keys, buttons, the D-pad and wheel. Mouse and trackball movement and analog gamepad axes start off. Use **Input devices → Configure → device → Keys and buttons** to enable movement or individual axes, or exclude keys. Existing approvals and disabled states are preserved.

## Sendspin automatic switching (optional)

Sendspin is **disabled by default** and never enables itself on startup or upgrade. Configure an approved server (`ws://` or `wss://` URL and server ID; proxies advertising `sendspin_discovery` expose `GET /v1/sendspin/discover` and `POST /v1/sendspin/probe` for mDNS discovery and confirmed URL lookup) and bind each speaker to a single approved route via Home Assistant. Idle server connections hold zero playback leases and use persistent opaque UUID client IDs. Bidirectional preemption is off by default; when enabled, group playback, unknown scope, paused playback, announcements, calls/microphone capture, draining states, and routes without `keep_connected` are always protected. Group transport commands are blocked unless single-target scope is verified at execution time. Proxies with `mpv` and PipeWire advertise `sendspin_local_announce` to mix local TTS/chimes onto the same verified output sink while automatically ducking and restoring Sendspin PCM volume. Disabling or removing Sendspin stops only Sendspin output and keeps existing Bluetooth pairings and Music Assistant entities.

When the approved receiver is connected and ready, individual volume and mute changes sync between Home Assistant and Music Assistant even while idle. Playback uses software gain by default. To link speaker buttons, lower the volume, enable physical volume sync during playback and confirm first use in **Settings → System → Repairs**. Sync applies to the current playback session. Mute stays in software. If `buffer_overflow` persists, stop playback, update the proxy and wait for the server to reconnect before playing again. Keep the Bluetooth pairing.

Muting the speaker stops an active local announcement. Unmuting does not replay it. If playback changes and cancels an announcement, check the current output and playback state before requesting another one.

If the approved server requires pairing, choose **Pair with Sendspin server** in the speaker’s Home Assistant audio menu to immediately display a one-time pairing token (`SP:...`, valid for five minutes). Paste it into the speaker’s pairing prompt in Music Assistant; closing the Home Assistant dialog keeps the token active so you can complete pairing in the same tab. The proxy clears the token as soon as pairing succeeds, expires, disconnects, or is explicitly cancelled. When disabling Sendspin offline, reconnect the proxy and confirm synchronization before removing it.

The current Sendspin protocol (`1.0.0-rc3`) does not report group member count in `group/update`. Even if preemption or Music Assistant announcement delegation was configured earlier, both stay blocked whenever single-speaker scope cannot be verified, and Home Assistant hides those options by default. To switch sources, stop playback in the original app, wait for the speaker to become idle, then start in the other app. If a start request fails, check the connection between Home Assistant and the proxy and wait until the speaker is ready before trying again.

Partial audio cancellation uses chunk start times. Restarting the output to discard cancelled chunks can also cut off sound just before the cutoff. Audio already sent to the speaker may still play.

Sendspin schedules PCM (16-bit, 44.1/48 kHz) audio using the server clock and compensates with BlueZ A2DP reported delay plus a 25 ms PipeWire estimate when available (falling back to 25 ms estimated for wired sinks or 50 ms for Bluetooth without delay reporting). It also receives album artwork (`Roles.ARTWORK`, JPEG/PNG/BMP up to 1 MiB, in memory only) and exposes it via `GET /v1/sendspin/speakers/{id}/artwork`. FLAC/Opus codecs and Sendspin Source remain deferred to keep the standalone binary lean. Playback closes after the last queued chunk on a normal stream end. Switching between 44.1 and 48 kHz may briefly interrupt sound while Bluadio verifies the same output path again. Real Music Assistant and physical Bluetooth hardware remain unverified. If synchronization keeps failing, check the server connection and speaker output, then restart playback in Music Assistant.
