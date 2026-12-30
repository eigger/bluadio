#!/bin/sh
set -eu
# Local test artifact only. Release signing and MPV packaging are separate.
# BLUADIO_TRUST names a trust.json (feed address and public keys) for builds that
# may update themselves. BLUADIO_OUT changes where dist and build are written.
out=${BLUADIO_OUT:-$PWD}
if [ -n "${BLUADIO_TRUST:-}" ]; then
    set -- --add-data "$(realpath "$BLUADIO_TRUST"):bluadio"
fi
exec uv run --locked --group bundle pyinstaller --clean --noconfirm --onefile \
    --name bluadio --copy-metadata bluadio --collect-all zeroconf --collect-all dbus_fast \
    --specpath "$out/build" --distpath "$out/dist" --workpath "$out/build/work" \
    "$@" tools/entry.py
