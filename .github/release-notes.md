## What’s new · 변경 사항

- With **Keep Bluetooth connected** off, disconnect a speaker that connects by itself, for example when switched on, after about 10 to 15 seconds without sound. Speakers playing audio or a call from another app stay connected. A speaker that keeps connecting is disconnected at most 3 times in 10 minutes. API v1 is unchanged. Tested with simulated Bluetooth, not yet with physical speakers.

- **블루투스 연결 유지**를 끈 스피커가 전원을 켤 때처럼 스스로 연결하면 약 10~15초 동안 소리가 없을 때 연결을 끊습니다. 다른 앱의 음악이나 통화 소리가 나는 스피커는 그대로 둡니다. 계속 다시 연결하는 스피커는 10분에 3번까지만 끊습니다. API v1은 바뀌지 않았습니다. 모의 Bluetooth로 시험했으며 실제 스피커로는 아직 확인하지 않았습니다.

Stop playback before updating. If 0.9.0 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.9.0이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
