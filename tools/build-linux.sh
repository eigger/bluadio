#!/bin/sh
set -eu
# Local test artifact only. Release signing and MPV packaging are separate.
exec uv run --locked --group bundle pyinstaller --clean --noconfirm --onefile \
    --name bluadio --copy-metadata bluadio --collect-all zeroconf --collect-all dbus_fast \
    --specpath build --distpath dist --workpath build/work tools/entry.py
