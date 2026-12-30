# Third-party software inventory

Preliminary inventory from a clean Linux ARM64 wheel install of 0.1.0.dev0. These identifiers come from package metadata. Repeat the inventory for the final frozen executable and retain all required notices before redistribution.

| Declared license | Packages |
| --- | --- |
| Apache-2.0 AND MIT | aiohttp 3.14.5 |
| Apache-2.0 | aiosignal 1.4.0, frozenlist 1.8.0, multidict 7.3.0, propcache 0.5.4, yarl 1.25.1 |
| MIT | attrs 26.1.0, dbus-fast 5.2.0, ifaddr 0.2.0 |
| LGPL-2.1-or-later | zeroconf 0.154.1 |
| BSD-3-Clause | idna 3.22 |
| PSF-2.0 | aiohappyeyeballs 2.7.1, typing_extensions 4.16.0 |

Review CPython, the PyInstaller bootloader, bundled native libraries and source availability for zeroconf before shipping a single-file executable. MPV, OpenSSL CLI, PipeWire, BlueZ and WirePlumber are provided by the host in the development setup. Review any future bundled copies separately.
