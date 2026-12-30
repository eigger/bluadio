# Bluadio

Play Home Assistant media on a Bluetooth speaker through a Linux host.

**English** · [한국어](README.ko.md) · [CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml) · [Releases](https://github.com/eigger/bluadio/releases)

Home Assistant → HTTPS and WebSocket → Bluadio → MPV → PipeWire → Bluetooth speaker

**Beta, not yet tested on real hardware.** Tests cover Debian 13 ARM64 containers and virtual speakers. On Debian 12 only service start and enrollment codes were checked. Raspberry Pi boot, physical Bluetooth output and simultaneous adapters still need testing.

## First run

Use a 64-bit ARM Debian-based Linux host. Sign in as the audio user. Prepare user systemd, BlueZ, PipeWire, WirePlumber, libspa-0.2-bluetooth, OpenSSL and MPV. Once the beta appears under [Releases](https://github.com/eigger/bluadio/releases), download the archive and `SHA256SUMS` to an empty folder and run there without sudo:

```sh
sha256sum -c SHA256SUMS
tar -xzf bluadio-0.1.0b1-linux-arm64.tar.gz
./bluadio preflight
./bluadio install
```

The beta is unsigned. The checksum detects a damaged download but does not prove who made the file. To build from a trusted checkout instead, install uv and binutils and run from the project root:

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

Resolve anything `preflight` reports before installing. For your own build use `./dist/bluadio install`. Installation creates a user service, startup link and CLI. It listens on all IPv4 interfaces on TCP 8787. Use only on a trusted LAN and keep the port off the internet. Enabling linger allows all this account’s user services to run before login. The installer leaves the firewall, default output and existing Bluetooth bonds unchanged.

## Connect Home Assistant

Follow the [integration guide](https://github.com/eigger/hass-bluadio/tree/main) for a development install. [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration) is for a future release. Set HA’s internal URL. Add Bluadio under Settings → Devices & services. Enter the host address, SHA-256 fingerprint from the local terminal and enrollment code. Approve only the intended speaker.

Codes expire after ten minutes. Run `~/.local/bin/bluadio enroll` for a new one. If the fingerprint changes, stop and verify it on the host. Use `~/.local/bin/bluadio revoke` to revoke access, then enroll again.

## Recovery and removal

- Run `~/.local/bin/bluadio status` and `~/.local/bin/bluadio doctor`. For startup failures inspect `journalctl --user -u bluadio.service` locally. Retry an interrupted install with the same binary.
- If playback stops, check speaker power, the selected route and PipeWire before retrying. The default output is never a fallback.
- The beta cannot update itself. To change versions: Stop playback in HA with the `media_player.media_stop` action and wait until the speaker is idle. Run `~/.local/bin/bluadio uninstall --keep-data` and install the new file. In HA open Bluadio → Configure → Reauthenticate or remove proxy, choose the proxy without selecting removal, then enter the new fingerprint and code on the reauthentication card in Devices & services. Do not add the integration again. Once signed releases are available, stop playback, run `~/.local/bin/bluadio update --check`, then `~/.local/bin/bluadio update`. Use `~/.local/bin/bluadio rollback` for the previous installed version. Preserve data and state directories if recovery fails.
- Remove the HA entry, then run `~/.local/bin/bluadio uninstall`. Add `--keep-data` to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

[Development and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [Third-party software](THIRD_PARTY.md) · [MIT License](LICENSE)
