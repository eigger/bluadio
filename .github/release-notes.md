## Bluadio 0.14.0 · API v1

Use hass-bluadio 0.12.0 with Bluadio 0.14.0 for same-headset Assist during playback. Allow microphone capture and profile switching only on an approved headset. The controller can suspend a fully received, seekable track up to 8 MiB when the service reports `finite_headset_resume` and the track is ready. Only a previously playing track can resume after confirmed output recovery and a successful response. Pause, stop or a changed connection cancels automatic resumption. For other sources, stop playback first. On failure check `bluadio doctor`, reconnect the original headset and check its state before requesting recovery. Never repeat an unconfirmed command.

Back up service data before updating. For managed installations use `~/.local/bin/bluadio rollback` to revert. Ethernet improved playback with BLE scanning in a user report. Long sessions and physical headset switching remain unverified.

재생 중 같은 헤드셋에서 Assist를 사용하려면 서비스 0.14.0과 hass-bluadio 0.12.0을 함께 사용하세요. 승인한 장치에서만 마이크와 프로필 전환을 허용하세요. 서비스가 `finite_headset_resume`을 제공하고 준비가 확인된 경우 완전히 수신된 8 MiB 이하의 탐색 가능한 곡을 보존합니다. 출력 복구와 응답 성공을 확인한 뒤 원래 재생 중이던 곡만 재개합니다. 일시정지·정지 또는 연결 변경 시 자동 재개하지 않습니다. 나머지 음원은 먼저 정지하세요. 실패하면 `bluadio doctor`로 상태를 확인하고 원래 헤드셋을 다시 연결하세요. 복구를 요청하기 전에 상태를 확인하고 결과가 불명확한 명령은 반복하지 마세요.

업데이트 전 데이터를 백업하세요. 관리형 설치에서는 `~/.local/bin/bluadio rollback`으로 되돌립니다. LAN 전환 후 BLE 검색 병행 재생이 크게 개선됐다는 사용자 관찰이 있습니다. 장시간 동작과 실제 헤드셋 전환은 미검증입니다.

[Host guide](https://github.com/eigger/bluadio/blob/v0.14.0/INSTALL.md) · [설치 안내](https://github.com/eigger/bluadio/blob/v0.14.0/INSTALL.ko.md)
