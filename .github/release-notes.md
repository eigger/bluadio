## What’s new · 변경 사항

- Add optional Home Assistant BLE proxy support via API v1 (`ble_proxy` capability, off by default for new and existing installs). Works with hass-bluadio 0.9.0; older Home Assistant integrations continue audio playback unchanged.
- Use a separate BlueZ D-Bus LE discovery session with per-adapter roles (`disabled`, `audio_only`, `ble_only`, `dual`), scan mode selection, separate connection opt-in, per-address/address-type approval, and an experimental single-slot limit.
- Track service-owned Just Works pairing records separately so existing OS bonds and other apps' connections are preserved, invalidate stale sessions/handles immediately on re-enrollment or revocation, keep unknown GATT/connect outcomes quarantined without repeating mutating commands, and fail closed when persisting BLE configuration fails (`storage_error`).
- Tested with simulated Bluetooth, private D-Bus, and virtual MPV+PipeWire playback (plus short single-adapter observation). Long-run A2DP+BLE coexistence and physical GATT writes, notifications, and pairing are not yet verified.

- API v1 기반 선택적 Home Assistant BLE 프록시 기능(`ble_proxy`)을 추가합니다(신규·기존 설치 모두 기본 꺼짐). hass-bluadio 0.9.0과 함께 사용하며, 구버전 HA 통합도 오디오 재생을 그대로 유지합니다.
- 별도 BlueZ D-Bus LE 검색 세션을 사용해 어댑터별 역할(`disabled`, `audio_only`, `ble_only`, `dual`), 검색 방식, 별도 연결 허용, 주소·유형별 승인, 실험적 단일 슬롯 제한을 지원합니다.
- 서비스가 생성한 Just Works 페어링만 기록해 기존 OS 페어링과 다른 앱의 연결을 보존하고, 재등록·폐기 시 기존 세션과 핸들을 즉시 무효화하며, 결과 불명 변경 명령과 연결은 중복 실행 없이 격리합니다. 설정 저장 실패 시 권한 확대 없이 안전하게 차단(`storage_error`)합니다.
- 모의 Bluetooth, 사설 D-Bus, 가상 MPV+PipeWire 재생으로 검증했습니다(단기 단일 어댑터 관측 포함). 장시간 A2DP+BLE 병행 운용과 실기기 GATT 쓰기·알림·페어링은 아직 확인하지 않았습니다.

[Installation](https://github.com/eigger/bluadio#first-run) · [설치 안내](https://github.com/eigger/bluadio/blob/main/README.ko.md#첫-실행)
