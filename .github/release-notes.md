## Bluadio 0.14.1 · API v1

Fix repeated Bluetooth proxy scan failures on BlueZ. When active discovery returns `InProgress`, Bluadio tries once to release its own discovery session. If release cannot be confirmed, it blocks further starts. Other applications keep their discovery sessions. No Home Assistant integration update or re-pairing is required.

Back up service data and stop playback before updating. If the proxy still reports `outcome_unknown` after the next refresh, restart the service. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated D-Bus responses. Raspberry Pi verification is pending.

Bluetooth 프록시에서 활성 검색 오류가 반복되는 문제를 수정했습니다. BlueZ가 `InProgress`를 반환하면 Bluadio는 자신의 검색 세션만 한 번 정리합니다. 정리 여부를 확인할 수 없으면 추가 검색 요청을 차단합니다. HA 통합 업데이트나 재페어링은 필요하지 않습니다.

업데이트 전에 서비스 데이터를 백업하고 재생을 멈추세요. 다음 상태 갱신 후에도 `outcome_unknown`이 계속되면 서비스를 재시작하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 되돌릴 수 있습니다. 모의 D-Bus에서 검증했으며 Raspberry Pi 실기기 검증은 남아 있습니다.
