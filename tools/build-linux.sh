#!/bin/sh
set -eu
# tools/package.py adds the required notices. Signing is separate and MPV is not bundled.
# BLUADIO_TRUST names a trust.json (feed address and public keys) for builds that
# may update themselves. BLUADIO_OUT changes where dist and build are written.
out=${BLUADIO_OUT:-$PWD}
if [ -n "${BLUADIO_TRUST:-}" ]; then
    set -- --add-data "$(realpath "$BLUADIO_TRUST"):bluadio"
fi
exec uv run --locked --no-dev --group bundle pyinstaller --clean --noconfirm --onefile \
    --name bluadio --copy-metadata bluadio --collect-all zeroconf --collect-all dbus_fast \
    --exclude-module readline \
    --specpath "$out/build" --distpath "$out/dist" --workpath "$out/build/work" \
    "$@" tools/entry.py
