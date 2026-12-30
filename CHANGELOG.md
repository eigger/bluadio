# Changelog

## 0.1.0b1 · Unreleased · API v1

- Register one or more Linux proxies with Home Assistant over HTTPS and WebSocket. Revoke access locally.
- Approve a speaker before pairing and choose its route. Playback stops when the selected output disappears.
- Install a per-user Linux service and remove it with optional settings retention.
- Install or remove with one pasted line, without git. The address stays the same for every version. The beta script accepts only the file it was packed with. Signed releases will be checked with a public key.
- Name the exact command to run when a system does not allow startup without login.
- Test signed updates and rollback with disposable keys. Development builds have no production feed.
- License the source under MIT.
- Pack the ARM64 program with third-party license texts. This beta is unsigned, cannot update itself and has not been tested on real hardware.

There is no previous public release to migrate. Preserve the existing data and state directories when testing reinstalls. Re-enroll after uninstall, including with `--keep-data`.
