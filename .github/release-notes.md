## What’s new · 변경 사항

- Use USB DAC, AUX and HDMI outputs as speakers. Select a preferred Bluetooth codec or wired audio format and check the negotiated output.
- Inspect Bluetooth delay reporting in `bluadio doctor`, `debug` and `monitor`. API v1 adds optional speaker field `a2dp_delay` for hass-bluadio 0.7.0. Playback timing is unchanged.

- USB DAC, AUX, HDMI 출력을 스피커로 사용할 수 있습니다. Bluetooth 코덱이나 유선 오디오 형식을 선택하고 실제 적용 결과를 확인하세요.
- `bluadio doctor`, `debug`, `monitor`에서 Bluetooth 지연 보고를 확인할 수 있습니다. hass-bluadio 0.7.0과 함께 사용하면 HA에서도 현재 보고값을 볼 수 있습니다. 재생 시점은 바꾸지 않습니다.

Stop playback before updating. If 0.8.0 is not offered yet, run `~/.local/bin/bluadio update --check` on the proxy.

업데이트 전에 재생을 정지하세요. 0.8.0이 아직 표시되지 않으면 프록시에서 `~/.local/bin/bluadio update --check`를 실행하세요.

## Install · 설치

64-bit ARM with Debian 13, Raspberry Pi OS 13 (trixie) or Ubuntu 24.04, or newer. Debian 12 (bookworm) is too old and the installer stops there without changes. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Updates · 업데이트

- This release is signed. The installer and `~/.local/bin/bluadio update` accept only files signed with the project key.
- A beta cannot update itself. Stop playback, then follow [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal) to change versions.
- 서명된 릴리스입니다. 설치 스크립트와 `~/.local/bin/bluadio update`는 프로젝트 키로 서명한 파일만 받아들입니다.
- 베타는 스스로 업데이트하지 못합니다. 재생을 멈춘 뒤 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차로 버전을 바꾸세요.
