# Bluadio

[![CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eigger/bluadio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/eigger/bluadio)](https://github.com/eigger/bluadio/releases)
[![Python](https://img.shields.io/badge/python-%3E%3D3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/github/license/eigger/bluadio)](https://github.com/eigger/bluadio/blob/main/LICENSE)
[![Self-hosted](https://img.shields.io/badge/hosting-self--hosted-2563EB)](install.sh)
[![Platform](https://img.shields.io/badge/platform-Linux%20ARM64-FCC624?logo=linux&logoColor=black)](#requirements)

Play Home Assistant media on Bluetooth speakers or wired outputs through a Linux host.

**English** · [한국어](README.ko.md)

Home Assistant → HTTPS and WebSocket → Bluadio → MPV → PipeWire → Bluetooth speaker or wired output

## Requirements

- A 64-bit ARM host with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. On Debian 12 (bookworm) the installer stops without changes.
- A wired output or a Classic Bluetooth adapter with an A2DP speaker.
- Home Assistant 2026.8.0 or newer with the [Bluadio integration](https://github.com/eigger/hass-bluadio).

## First run

Sign in over SSH as the audio user, not root, and paste one line:

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

When it finishes it shows the address, fingerprint and code for Home Assistant. On the way it may do the following:

- **Packages:** Bluadio needs `openssl`, `bluez`, `pipewire`, `pipewire-bin`, `wireplumber`, `libspa-0.2-bluetooth` and `mpv`. The script lists missing ones and asks before installing them with sudo. After installing audio packages it asks you to sign in again and paste the same line.
- **Startup without login:** It asks once before enabling linger. This lets all this account’s user services run before login.
- **Bluetooth:** If Bluetooth is blocked, the script lifts the block without asking, with sudo if needed. The service turns the adapter on when it starts and when you search for speakers, unless another adapter is on.

Installation creates a user service, startup link and CLI. It leaves the firewall, default output and existing Bluetooth bonds unchanged. The service listens on all IPv4 interfaces on TCP 8787. Use it only on a trusted LAN and keep the port off the internet.

Without a terminal the script only prints the package command. Use `| sh -s -- install --enable-linger` to approve startup without login in advance.

### Versions and signatures

The address stays the same for every version. It runs the `install.sh` attached to the newest stable release, or to the newest beta while there is no stable one. To install a specific version, use the address of `install.sh` under that release.

Stable releases are signed. Their installer carries the project’s public key and refuses files signed with any other. A beta is unsigned, so its installer accepts only the one file whose checksum it contains. Either way, trust in the script itself rests on the GitHub address. To read the code first, open the address in a browser.

### Build from source

In a trusted checkout, install uv and binutils, prepare the packages listed above and run from the project root:

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

Resolve anything `preflight` reports, then run `./dist/bluadio install`.

## Connect Home Assistant

1. Install the integration through [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration) and restart Home Assistant. The [integration guide](https://github.com/eigger/hass-bluadio#installation) has the details.
2. Set HA’s internal URL.
3. Add Bluadio under Settings → Devices & services. Enter the host address, SHA-256 fingerprint from the local terminal and enrollment code.
4. Approve only the intended speaker.

Codes expire after ten minutes. Run `~/.local/bin/bluadio enroll` for a new one. If the fingerprint changes, stop and verify it on the host. Use `~/.local/bin/bluadio revoke` to revoke access, then enroll again.

## Playback in Home Assistant

**Wired outputs** require support in both the service and integration. In Bluadio → **Add speaker**, select a USB DAC, AUX or HDMI output and choose **Create**. Each output gets its own media player. Removing a registration leaves host audio settings intact.

Run `wpctl status` as the service user on the proxy and check Audio → Sinks. Only active profiles with distinct PipeWire outputs appear. Jacks sharing an output cannot be selected separately, and unplugging an AUX cable may leave the output visible. Reconnect a USB DAC to the same port to restore the existing player if the output identity is unchanged. Restart playback manually. Wired outputs have been tested with simulated devices.

These features need current versions of both the service and the integration.

- **Queue:** HA owns the queue, repeat and shuffle. After a track ends normally, the proxy keeps the output for up to 15 seconds while it waits for the next one.
- **Announcements:** Speech pauses music for up to 120 seconds on the same output. Volume, mute, pause or resume interrupts it. After a stop or a new track, the paused music does not return.
- **Seeking:** You can seek within the part of a track held by the proxy. A refused seek leaves playback running. For long tracks, each MPV process can cache up to 32 MiB ahead and 32 MiB behind the playhead, in addition to its own memory use.
- **Sound modes:** Flat (default), Voice and Bass. If playback fails, select Flat, stop and check access to the HA file.

### Output quality

On the speaker's device page in Home Assistant, under **Configuration**, choose **Preferred Bluetooth codec** or **Preferred wired format** (hass-bluadio 0.8.0 or later; 0.7.0 has them in **Change speaker settings**). Preferences apply on the next playback. Update both the integration and proxy. Older proxies keep their previous behavior.

- For Bluetooth, **Prefer quality** requests the PipeWire quality profile or its default A2DP profile. You can also choose a codec. Automatic and unsupported selections leave the current profile unchanged. A profile change can affect other apps using that device.
- For USB DAC, AUX and HDMI, choose the MPV sample rate. Keep **Automatic** to avoid forcing conversion when the source rate differs. Higher rates do not guarantee better sound.

The selector lists options reported through PipeWire for connected outputs. For wired devices, choose a rate alone or a supported combination with 16-, 24- or 32-bit integer PCM or 32-bit floating-point PCM. If only Automatic appears, play through that device and wait briefly. Your saved choice is always kept.

For **24-bit wired playback**, 3 B means three bytes per sample (`S24LE`), and 4 B means 24 valid bits in four bytes (`S24_32LE`). MPV delivers 32-bit integer samples to PipeWire. Bluadio temporarily requests the selected packing on the ALSA sink. Devices reporting only 32-bit formats do not offer a 24-bit choice.

Bluadio changes packing only on a suspended output without linked streams. For `output_busy`, stop other playback and wait a few seconds before playing again. For `format_failed`, choose Automatic. Bluadio restores the temporary setting once playback starts. If restoration fails or a forced shutdown leaves the format fixed, stop all playback before reconnecting the device or restarting PipeWire.

**Output setting comparison** compares the current track request with the observed output. For example, a 96 kHz request with a 48 kHz reading shows **Mismatch**. Automatic and Prefer quality have separate states because neither specifies an exact value. Attributes include the saved choice (`configured`), current track request (`requested`) and their respective comparisons (`configured_comparison` and `comparison`). Edits apply on next playback. A `fallback` of `not_advertised` means the playback route did not report support. `profile_failed` means the Bluetooth profile command failed. Playback then uses the same device with its existing settings.

During playback, check the device diagnostic sensor for the Bluetooth codec or wired rate. Attributes show the PipeWire output rate in Hz, channel count and PCM format when available. Transmission bitrate is not measured. Missing or idle readings show as unknown. If playback fails, choose Automatic, disconnect and play again.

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

During playback, check `a2dp_delay` in `bluadio doctor`. Reporting is `available` if BlueZ exposed a Delay value and `unknown` if unconfirmed. An empty list means no output transport was observed. `initial_ms` and `current_ms` show the first observed and current reported values. A missing value is `null`, distinct from zero. Each transport retains its last 16 `changes` with Unix time in seconds, delay in ms and transport state. The last four closed transports remain available until service restart. Watch new `bluetooth.delay` events with `bluadio monitor`. This neither measures acoustic latency nor adjusts playback.

Update both the service and hass-bluadio to see reporting status and current delay in ms under **Diagnostics** on each Bluetooth speaker in Home Assistant.

Playback ends when the terminal closes. While Home Assistant uses the adapter these commands answer `busy`, and the other way round. To use the speaker in Home Assistant, approve it there too. Files must be outside `/tmp`.

## Recovery and removal

### Troubleshooting

- Run `~/.local/bin/bluadio status` and `~/.local/bin/bluadio doctor`. For startup failures run `~/.local/bin/bluadio logs`.
- Retry an interrupted install with the same line or binary.
- If playback stops, check speaker power, the selected route and PipeWire before retrying. The default output is never a fallback.

### Update a stable release

Stop playback first. Then install the update from its entity in Home Assistant, or on the host:

```sh
~/.local/bin/bluadio update --check
~/.local/bin/bluadio update
```

`~/.local/bin/bluadio rollback` returns to the previous installed version. Preserve data and state directories if recovery fails.

### Change a beta or development build

These builds cannot update themselves.

1. Stop playback in HA with the `media_player.media_stop` action and wait until the speaker is idle.
2. Run `~/.local/bin/bluadio uninstall --keep-data` and install the new version.
3. In HA open Bluadio → Configure → Reauthenticate or remove proxy and choose the proxy without selecting removal.
4. Enter the new fingerprint and code on the reauthentication card in Devices & services. Do not add the integration again.

### Remove

Remove the HA entry first, then paste:

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

`~/.local/bin/bluadio uninstall` does the same. Add `--keep-data` to either to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

[Development and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [Third-party software](THIRD_PARTY.md) · [MIT License](LICENSE)
