**Beta. Not yet tested on real hardware.** Playback through a physical Bluetooth speaker, Raspberry Pi boot, adapter removal and power loss have not been verified. Tests used ARM64 Linux containers, simulated Bluetooth and virtual speakers.

**베타입니다. 실제 기기에서 검증하지 않았습니다.** 실제 Bluetooth 스피커 재생, Raspberry Pi 부팅, 어댑터 제거, 전원 차단은 확인하지 못했습니다. ARM64 Linux 컨테이너와 모의 Bluetooth, 가상 스피커로 시험했습니다.

## Install · 설치

64-bit ARM Debian-based Linux only. Sign in as the audio user and do not use sudo. The [README](https://github.com/eigger/bluadio#first-run) has one-line commands to install and remove it.

64비트 ARM Debian 계열 Linux 전용입니다. 오디오 사용자로 로그인하고 sudo는 사용하지 마세요. 한 줄 설치와 제거 명령은 [README](https://github.com/eigger/bluadio/blob/main/README.ko.md)에 있습니다.

## Known limits · 제한

- This build is unsigned and cannot update itself. `SHA256SUMS` detects a damaged download. It does not prove who made the file. To move to another version, follow the steps under [Recovery and removal](https://github.com/eigger/bluadio#recovery-and-removal). Stop playback first.
- 서명하지 않은 빌드이며 자동 업데이트를 지원하지 않습니다. `SHA256SUMS`는 다운로드 손상만 확인하며 배포자를 증명하지 않습니다. 다른 버전으로 바꾸려면 먼저 재생을 멈추고 [복구와 제거](https://github.com/eigger/bluadio/blob/main/README.ko.md#복구와-제거)의 절차를 따르세요.
