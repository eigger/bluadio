## Bluadio 0.19.0 · API v1

Adds Sendspin server mDNS discovery (`GET /v1/sendspin/discover`) and confirmed URL lookup (`POST /v1/sendspin/probe`) under `sendspin_discovery`, replaces dynamic PIN pairing with one-click one-time `PAIRING_PSK` (`SP:...`, 5-minute expiry) token pairing, and includes Sendspin playback stabilization, adaptive startup lead time, and idle/device volume sync from `#76`. Update the proxy first and then the Home Assistant integration to `0.19.0`.

Sendspin 서버 mDNS 자동 발견(`GET /v1/sendspin/discover`)과 확인 기반 주소 조회(`POST /v1/sendspin/probe`, `sendspin_discovery`)를 추가하고, 동적 PIN 대신 일회용 `PAIRING_PSK`(`SP:...`, 5분 유효) 토큰 페어링으로 전환했습니다. `#76`의 Sendspin 재생 안정화, 시작 선행 시간 자동 조정, 대기·장치 음량 동기화도 함께 포함됩니다. 프록시부터 업데이트한 뒤 HA 통합을 `0.19.0`으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers, LAN mDNS discovery, and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커, 실제 LAN mDNS 발견, 실제 Music Assistant는 미검증입니다.
