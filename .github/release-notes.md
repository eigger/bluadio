## Bluadio 0.13.0 · API v1

- Register Bluetooth devices, monitor battery levels, receive AVRCP and HID events, and learn button gestures.
- Control device volume on the active Bluetooth route. MPV remains the default. Selecting a different control leaves both gains unchanged.
- Capture audio from an approved HFP/HSP headset. Using the same headset for playback and capture requires device consent and a confirmed pause. Playback never resumes automatically.
- Check readiness with `bluadio doctor`. New Home Assistant controls require a compatible integration. Physical headset and end-to-end HA testing remain outstanding.

**Upgrade and rollback** — The database moves from schema 6 to 7. Back up service data before updating. For managed updates use `~/.local/bin/bluadio rollback` to return to the previous version. Replacing only the binary leaves an incompatible database. Older versions cannot retain the new device records.

## 변경 사항

- Bluetooth 장치 등록, 배터리 조회, AVRCP·HID 이벤트와 버튼 학습을 지원합니다.
- 재생 중인 Bluetooth 장치의 음량을 조절할 수 있습니다. 기본 제어는 MPV이며 제어 대상을 바꾸는 순간에는 음량이 변하지 않습니다.
- 승인한 HFP/HSP 헤드셋의 마이크를 사용할 수 있습니다. 같은 헤드셋에서 재생과 수음을 전환하려면 장치별 동의와 일시정지 확인이 필요합니다. 재생은 자동으로 재개되지 않습니다.
- `bluadio doctor`로 준비 상태를 확인하세요. HA에서 새 기능을 사용하려면 이를 지원하는 통합 버전이 필요합니다. 실기기 및 HA 연동 검증은 남아 있습니다.

**업데이트와 복구** — DB 스키마가 6에서 7로 변경됩니다. 업데이트 전에 서비스 데이터를 백업하세요. 내장 업데이트로 설치했다면 `~/.local/bin/bluadio rollback`으로 이전 버전으로 돌아가세요. 실행 파일만 교체하면 구버전에서 DB를 열 수 없습니다. 구버전에는 신규 장치 등록 정보가 유지되지 않습니다.

[Host guide](https://github.com/eigger/bluadio/blob/v0.13.0/INSTALL.md) · [설치 및 진단 안내](https://github.com/eigger/bluadio/blob/v0.13.0/INSTALL.ko.md)
