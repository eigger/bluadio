# Contributing

Use a Linux user account with uv, OpenSSL and dbus-daemon. Read [the design](DESIGN.md) and [acceptance tasks](TASKS.md). Use synthetic devices and isolated data directories. Keep enrollment data, recordings and addresses out of commits and CI output.

```sh
uv sync --locked --python 3.14
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src
uv run --locked python -m pytest -q
```

Repeat with Python 3.12. See [CI](.github/workflows/ci.yml) for the minimum dependency and clean wheel checks. Run actionlint after workflow changes.

## Virtual audio

On Debian trixie install pipewire, pipewire-bin, wireplumber, mpv and ffmpeg. In Docker use `--init` so orphaned children are reaped. Run `uv run --locked python tools/audio_smoke.py`. The script starts a private D-Bus and PipeWire session. It measures virtual outputs and simulates Bluetooth devices.

Run `uv run --locked python tools/audio_smoke.py --memory` separately on the target host to sample total MPV RSS with 1, 2 and 4 virtual speakers. It generates a 400-second stereo WAV, seeks each player to 145 seconds and checks a short output sample from every sink. Allow space for the 77 MB WAV and memory for four players. RSS counts shared pages more than once. This is a snapshot, not a peak or continuous dropout measurement.

## Package rehearsal

On Linux ARM64 or x86_64 run `sh tools/build-linux.sh` and `.venv/bin/python tools/package_smoke.py`. The test deletes the temporary key and archive. A development build uses a synthetic stable manifest version to exercise parsing. It cannot pass the candidate tag check. Never distribute these files.

## Release

Merge the version, `uv.lock`, `CHANGELOG.md` and `.github/release-notes.md` to main. Then publish a GitHub release with a new tag such as `v0.6.0` on main and tick **Set as a pre-release**. Publishing starts the Release workflow, which builds and tests on ARM64 and x86_64, joins both builds with `tools/combine.py`, signs a stable version and attaches the files. If either build fails, nothing is attached. Leave the description empty to use the notes from the repository.

As a pre-release it stays out of the way until its files are attached, so users keep getting the previous version. The workflow then makes a stable tag the latest release. If you forget the tick, the workflow sets it, but installs and update checks fail until it starts. A beta tag such as `v0.6.0b1` is not signed and stays a pre-release. After a failure, rerun the failed jobs or run the workflow from main with the tag. It never replaces the files of a complete release. If workflow files on main changed after the tag, GitHub does not let it finish: release a new version. A tag cannot be moved or deleted, so fix a wrong version with a new one. The signing key is available only to jobs on main. Run the workflow without a tag for a trial build of any branch.

### Signing key

The owner runs `sh tools/new-key.sh` once to create the signing key and commits the `tools/trust.json` it writes. A stable version cannot be packed without that file. Build one locally with `BLUADIO_TRUST=tools/trust.json sh tools/build-linux.sh`.

## Installer

Edit the one-line installer in `tools/install.sh`. Run `shellcheck install.sh tools/*.sh` and `python -m pytest tests/test_install_script.py`. The tests serve a throwaway signed release over local HTTPS. `tools/combine.py` writes a filled copy for a beta or stable version. Never commit it. The root `install.sh` is the fixed public address. It only finds the newest release and applies to new installations as soon as it reaches main, so keep checks out of it.

With an active user systemd session run `.venv/bin/python tools/install_smoke.py dist/bluadio` to check installation in a temporary home. Record missing coverage and independently review sensitive changes as described in TASKS.md.

## Selecting CI tests

The test_scope action follows the test selection rules in hass-repo-standards v1.4.0. A PR changing only Markdown documentation, documentation images or the paired Bluadio version in pyproject.toml and uv.lock skips full tests. Documentation still runs the API example and public installer checks. Lint continues. Uncovered examples, dependency changes, missing comparisons and manual or scheduled runs use full tests.

A main push needs proof of a successful test step for the same job and workflow. A merged PR must have the same tree and contain its base. Documentation and version pushes can trace back up to ten first parents across non-code changes. Cross tests must also match the other checkout revision. Failure to verify runs the tests. Release packaging, installation, signature checks and publication are independent.
