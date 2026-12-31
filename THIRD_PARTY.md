# Third-party software inventory

Python packages in the Linux ARM64 and x86_64 executables, from package metadata. `tools/package.py` collects the full texts for the versions actually installed into `THIRD_PARTY_LICENSES.txt` inside each archive.

| Declared license | Packages |
| --- | --- |
| Apache-2.0 AND MIT | aiohttp 3.14.5 |
| Apache-2.0 | aiosignal 1.4.0, frozenlist 1.8.0, multidict 7.3.0, propcache 0.5.4, yarl 1.25.1 |
| MIT | attrs 26.1.0, dbus-fast 5.2.0, ifaddr 0.2.0 |
| LGPL-2.1-or-later | zeroconf 0.154.1 |
| BSD-3-Clause | idna 3.22 |
| PSF-2.0 | aiohappyeyeballs 2.7.1, typing_extensions 4.16.0 |

The archive also covers CPython, the PyInstaller bootloader, libgcc, libstdc++ and the [libraries compiled into the runtime](licenses/README.md), and says where to get the zeroconf source and how to rebuild. Update `licenses` when the Python runtime changes. MPV, OpenSSL CLI, PipeWire, BlueZ and WirePlumber are provided by the host in the development setup. Review any future bundled copies separately.
