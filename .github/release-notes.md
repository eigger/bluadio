**Not yet tested on real hardware.** Playback through a physical Bluetooth speaker, Raspberry Pi boot, adapter removal and power loss have not been verified. Tests used ARM64 Linux containers, simulated Bluetooth and virtual speakers.

**실제 기기에서 검증하지 않았습니다.** 실제 Bluetooth 스피커 재생, Raspberry Pi 부팅, 어댑터 제거, 전원 차단은 확인하지 못했습니다. ARM64 Linux 컨테이너와 모의 Bluetooth, 가상 스피커로 시험했습니다.

## Playback · 재생

Update the Home Assistant integration to 0.3.0 for automatic queue advance, announcements with music restoration and Flat, Voice and Bass modes. This release also adds seeking and allows registered controllers to install updates. Stop playback before updating.

Home Assistant 통합 0.3.0과 함께 사용하면 자동으로 다음 곡을 재생하고, 음성 안내 후 원곡을 복원하며, 세 가지 음향 모드를 선택할 수 있습니다. 재생 위치 이동과 기존 등록으로 업데이트 설치도 지원합니다. 업데이트 전에 재생을 정지하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
