**Not yet tested on real hardware.** Playback through a physical Bluetooth speaker, Raspberry Pi boot, adapter removal and power loss have not been verified. Tests used ARM64 Linux containers, simulated Bluetooth and virtual speakers.

**실제 기기에서 검증하지 않았습니다.** 실제 Bluetooth 스피커 재생, Raspberry Pi 부팅, 어댑터 제거, 전원 차단은 확인하지 못했습니다. ARM64 Linux 컨테이너와 모의 Bluetooth, 가상 스피커로 시험했습니다.

## What’s new · 변경 사항

- Check for updates every 6 hours and within 30 seconds of starting. Home Assistant no longer shows **Unknown** for up to 10 minutes after an update.
- Let Home Assistant check for a new release at once and show when the last check succeeded or failed. This needs an integration version after 0.3.0. Playback works as before with 0.3.0.
- 6시간마다, 그리고 시작 후 30초 안에 업데이트를 확인합니다. 업데이트 직후 Home Assistant에 최대 10분 동안 **알 수 없음**으로 표시되던 문제를 고쳤습니다.
- Home Assistant에서 새 버전을 바로 확인하고, 마지막 확인 시각과 실패 여부를 볼 수 있습니다. 0.3.0 다음 버전의 통합이 필요합니다. 0.3.0에서도 재생은 그대로 동작합니다.

Stop playback before updating. If 0.6.0 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.6.0이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
