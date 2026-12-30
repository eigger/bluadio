## What’s new · 변경 사항

- Verify A2DP connection during pairing, include already-paired speakers in manual scans, and fall back to `Device1.Disconnect()` for multi-profile speakers that stay connected after `DisconnectProfile`.
- Treat `AlreadyConnected` from BlueZ on `ConnectProfile` as success so speakers that auto-reconnect after disconnect start playback cleanly.
- Report live update progress (`0–95%`) to Home Assistant while preparing and staging updates (needs integration 0.4.1 or newer to display it; older integrations continue to work).
- 페어링 시 A2DP 연결을 확인하고 수동 검색에 이미 페어링된 스피커를 표시하며, `DisconnectProfile` 이후에도 연결이 유지되는 다중 프로필 스피커는 `Device1.Disconnect()`로 해제합니다.
- 연결 해제 후 자동 재연결되는 스피커에서 `ConnectProfile`이 `AlreadyConnected`를 반환해도 재생을 정상 시작하도록 처리합니다.
- 업데이트 준비·전환 단계 진행률(`0–95%`)을 Home Assistant에 실시간 보고합니다(표시하려면 통합 0.4.1 이상 필요, 구버전 통합에서도 그대로 동작).

Stop playback before updating. If 0.6.1 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.6.1이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
