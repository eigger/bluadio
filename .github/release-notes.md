## What’s new · 변경 사항

- Report the real Bluetooth connection of idle speakers. With **Keep Bluetooth connected** on, a speaker that was switched off, or whose adapter was unplugged, still appeared connected. Integration 0.6.0 or newer shows this state as a sensor; older integrations continue to work.
- 대기 중인 스피커의 실제 블루투스 연결 상태를 보고합니다. **블루투스 연결 유지**를 켠 스피커의 전원을 끄거나 어댑터를 뽑아도 연결된 것으로 남던 문제를 고쳤습니다. 통합 0.6.0 이상에서 센서로 표시하며 구버전 통합도 그대로 동작합니다.

Stop playback before updating. If 0.7.1 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.7.1이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
