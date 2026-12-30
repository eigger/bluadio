# Bluadio

Play Home Assistant media on a Bluetooth speaker through a Linux host.

**English** · [한국어](README.ko.md) · [CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml) · [Releases](https://github.com/eigger/bluadio/releases)

Home Assistant → HTTPS and WebSocket → Bluadio → MPV → PipeWire → Bluetooth speaker

**Development build.** No public installer or stable release yet. Tests cover Debian ARM64 containers and virtual speakers. Raspberry Pi boot, physical Bluetooth output and simultaneous adapters still need testing.

## First run

Use a trusted checkout on a Debian-based Linux host with Python 3.12 or 3.14, uv, binutils and OpenSSL. Sign in as the audio user. Prepare user systemd, BlueZ, PipeWire, WirePlumber, libspa-0.2-bluetooth and MPV. Run from the project root without sudo.

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

Resolve missing components before running `./dist/bluadio install`. Installation creates a user service, startup link and CLI. It listens on all IPv4 interfaces on TCP 8787. Use only on a trusted LAN and keep the port off the internet. Enabling linger allows all this account’s user services to run before login. The installer leaves the firewall, default output and existing Bluetooth bonds unchanged.

## Connect Home Assistant

Follow the [integration guide](https://github.com/eigger/hass-bluadio/tree/feature/integration) for a development install. [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration) is for a future release. Set HA’s internal URL. Add Bluadio under Settings → Devices & services. Enter the host address, SHA-256 fingerprint from the local terminal and enrollment code. Approve only the intended speaker.

Codes expire after ten minutes. Run `~/.local/bin/bluadio enroll` for a new one. If the fingerprint changes, stop and verify it on the host. Use `~/.local/bin/bluadio revoke` to revoke access, then enroll again.

## Recovery and removal

- Run `~/.local/bin/bluadio status` and `~/.local/bin/bluadio doctor`. For startup failures inspect `journalctl --user -u bluadio.service` locally. Retry an interrupted install with the same binary.
- If playback stops, check speaker power, the selected route and PipeWire before retrying. The default output is never a fallback.
- Development builds have no update feed. Once signed releases are available, stop playback, run `~/.local/bin/bluadio update --check`, then `~/.local/bin/bluadio update`. Use `~/.local/bin/bluadio rollback` for the previous installed version. Preserve data and state directories if recovery fails.
- Remove the HA entry, then run `~/.local/bin/bluadio uninstall`. Add `--keep-data` to retain device identity and discovery settings across reinstall. Credentials are removed. Shared packages, bonds and linger settings remain.

[Development and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [Third-party software](THIRD_PARTY.md) · [MIT License](LICENSE)
