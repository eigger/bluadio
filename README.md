# Bluadio

Play Home Assistant media on a Bluetooth speaker through a Linux host.

**English** · [한국어](README.ko.md) · [CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml) · [Releases](https://github.com/eigger/bluadio/releases)

Home Assistant → HTTPS and WebSocket → Bluadio → MPV → PipeWire → Bluetooth speaker

**Not yet tested on real hardware.** Tests cover Debian 13 ARM64 containers and virtual speakers. On Debian 12 only service start and enrollment codes were checked. Raspberry Pi boot, physical Bluetooth output and simultaneous adapters still need testing.

## First run

Use a 64-bit ARM host with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. On Debian 12 (bookworm) the installer stops without changes. Sign in over SSH as the audio user, not root, and paste one line:

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

Bluadio needs `openssl`, `bluez`, `pipewire`, `pipewire-bin`, `wireplumber`, `libspa-0.2-bluetooth` and `mpv`. If any are missing, the script lists them and asks before installing them with sudo. After installing audio packages it asks you to sign in again and paste the same line. Without a terminal it only prints the command. The packages stay when you remove Bluadio. If Bluetooth is blocked, the script lifts the block without asking, with sudo if needed. The service turns the adapter on when it starts and when you search for speakers, unless another adapter is on. It asks once before allowing startup without login. When it finishes it shows the address, fingerprint and code for Home Assistant.

To remove Bluadio, delete its Home Assistant entry and paste:

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

Add `--keep-data` to retain device identity and discovery settings. For installation without a terminal use `| sh -s -- install --enable-linger`. This approves startup without login for all this account’s services.

The address stays the same for every version. It uses the newest stable release, or the newest beta while there is no stable one. To install a specific version, use the address of `install.sh` under that release.

Stable releases are signed. Their installer carries the project’s public key and refuses files signed with any other. A beta is unsigned, so its installer accepts only the one file whose checksum it contains. Either way, trust in the script itself rests on the GitHub address. To read the code first, open the address in a browser. It runs the `install.sh` attached to the release.

To build from a trusted checkout instead, install uv and binutils, prepare the packages the script names and run from the project root:

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

Resolve anything `preflight` reports, then run `./dist/bluadio install`. Installation creates a user service, startup link and CLI. It listens on all IPv4 interfaces on TCP 8787. Use only on a trusted LAN and keep the port off the internet. Enabling linger allows all this account’s user services to run before login. The installer leaves the firewall, default output and existing Bluetooth bonds unchanged.

## Connect Home Assistant

Install the integration through [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration) and restart Home Assistant. It needs Home Assistant 2026.8.0 or newer. The [integration guide](https://github.com/eigger/hass-bluadio#installation) has the details. Set HA’s internal URL. Add Bluadio under Settings → Devices & services. Enter the host address, SHA-256 fingerprint from the local terminal and enrollment code. Approve only the intended speaker.

Codes expire after ten minutes. Run `~/.local/bin/bluadio enroll` for a new one. If the fingerprint changes, stop and verify it on the host. Use `~/.local/bin/bluadio revoke` to revoke access, then enroll again.

Service updates can be installed from the update entity in Home Assistant. Stop playback first.

In Home Assistant, you can seek within the part of a track held by the proxy. A refused seek leaves playback running. For long tracks, each MPV process can cache up to 32 MiB ahead and 32 MiB behind the playhead, in addition to its own memory use.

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

## Recovery and removal

- Run `~/.local/bin/bluadio status` and `~/.local/bin/bluadio doctor`. For startup failures run `~/.local/bin/bluadio logs`. Retry an interrupted install with the same binary.
- If playback stops, check speaker power, the selected route and PipeWire before retrying. The default output is never a fallback.
- To update a stable release, stop playback, run `~/.local/bin/bluadio update --check`, then `~/.local/bin/bluadio update`. Use `~/.local/bin/bluadio rollback` for the previous installed version. Preserve data and state directories if recovery fails.
- A beta or development build cannot update itself. To change versions: Stop playback in HA with the `media_player.media_stop` action and wait until the speaker is idle. Run `~/.local/bin/bluadio uninstall --keep-data` and install the new file. In HA open Bluadio → Configure → Reauthenticate or remove proxy, choose the proxy without selecting removal, then enter the new fingerprint and code on the reauthentication card in Devices & services. Do not add the integration again.
- Remove the HA entry, then paste the removal line above or run `~/.local/bin/bluadio uninstall`. Add `--keep-data` to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

[Development and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [Third-party software](THIRD_PARTY.md) · [MIT License](LICENSE)

## HA playback extensions

Update both components for automatic advance on the same output. HA owns the queue, repeat and shuffle. The proxy waits up to 15 seconds after normal completion for the next command. Announcements pause music for up to 120 seconds on the same output. Volume, mute, pause or resume interrupts speech. Stop and track replacement cancel restoration. Sound modes are Flat (default), Voice and Bass. If playback fails, select Flat, stop and check access to the HA file.
