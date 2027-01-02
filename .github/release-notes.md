## Bluadio 0.20.1 · API v1

Adds passive hardware and software metadata (`host` on `GET /v1/state` and optional `device_info` on Bluetooth speakers, wired PipeWire outputs, and registered Bluetooth devices) without opening any additional Bluetooth/BLE/GATT connections or exposing MAC addresses. Also enriches Sendspin (Music Assistant) `ClientHello` `device_info` with `manufacturer`, `product_name`, and `software_version` (UTF-8 64-byte trimmed, omitting `mac_address` to prevent multi-speaker collisions on one proxy).

Host metadata (`/proc/device-tree/model`, DMI, `/etc/os-release`) and optional `usb.ids` are preloaded off the event loop during startup. Bluetooth metadata uses verified Bluetooth SIG Company Identifiers, GAP Appearance mappings, and BCD `bcdDevice` decoding, and MAC-like strings are filtered out in colon, hyphen, underscore, and dot formats.

추가 Bluetooth/BLE/GATT 연결이나 MAC 주소 노출 없이 수동 메타데이터(`GET /v1/state`의 `host`, 블루투스 스피커·유선 PipeWire 출력·등록 블루투스 장치의 선택적 `device_info`)를 제공합니다. Sendspin(Music Assistant) `ClientHello`의 `device_info`에도 `manufacturer`, `product_name`, `software_version`을 채워 전송합니다(UTF-8 64바이트 제한, 단일 프록시 다중 스피커 충돌 방지를 위해 `mac_address`는 제외).

호스트 메타데이터(`/proc/device-tree/model`, DMI, `/etc/os-release`)와 선택적 `usb.ids`는 시작 시 이벤트 루프 밖에서 미리 읽습니다. Bluetooth 메타데이터는 검증된 Bluetooth SIG Company ID, GAP Appearance, BCD `bcdDevice`를 사용하며 콜론·하이픈·밑줄·점 형식의 MAC 문자열을 제거합니다.

Stop playback and back up service data before updating. Update the proxy first, then Home Assistant to `0.20.3`. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with automated CI/simulated tests; real hardware and Music Assistant UI rendering remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 프록시부터 업데이트한 뒤 HA 통합을 `0.20.3`으로 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 자동 CI 및 모의 시험으로 검증했으며 실기기 및 Music Assistant 실제 UI 표시는 미검증입니다.
