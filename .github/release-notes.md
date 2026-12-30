## What’s new · 변경 사항

- Add per-speaker `keep_connected` support so speakers that power off or sleep on disconnect stay connected across pairing, playback end, and `stop`, while still disconnecting on explicit disconnect, speaker switch, disabling `keep_connected`, or cancelled pairing (needs integration 0.5.0 or newer for the per-speaker switch and settings; older integrations continue to work).
- On single-connection adapters, automatically disconnect idle connected peer speakers on the same adapter and retry once when connecting another speaker fails with `disconnected`.
- Remove periodic background auto-scanning; `PUT /v1/discovery` stays for API v1 compatibility and always returns `{"enabled": false}`.
- 스피커별 `keep_connected` 옵션을 추가해 페어링·재생 종료·정지 시에도 연결을 유지합니다. 명시적 해제·스피커 전환·옵션 해제·페어링 취소 시에는 연결을 끊습니다(스피커별 스위치·설정은 통합 0.5.0 이상 필요, 구버전 통합에서도 그대로 동작).
- 단일 연결 어댑터에서 다른 스피커 연결이 `disconnected`로 실패하면 같은 어댑터의 유휴 연결 스피커를 해제한 뒤 1회 재시도합니다.
- 백그라운드 자동 검색을 제거했습니다. `PUT /v1/discovery`는 API v1 호환을 위해 유지하며 항상 `{"enabled": false}`를 반환합니다.

Stop playback before updating. If 0.7.0 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.7.0이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
