## Bluadio 0.19.1 · API v1

Exposes `paired` (`true`/`false`/`null`) in Sendspin speaker state (`/v1/sendspin/state`) and `sendspin.state_changed` events, pushing updates immediately when the pairing watcher detects completion (`0.5s` check while a pairing window is open) or when pairing returns `status="paired"`. Clears `paired` on disconnect, teardown, cancellation, and error/race paths without leaking tokens, PSKs, URLs, or server IDs. Update the proxy first and then the Home Assistant integration to `0.19.1`.

Sendspin 스피커 상태(`/v1/sendspin/state`)와 `sendspin.state_changed` 이벤트에 `paired`(`true`/`false`/`null`)를 추가했습니다. 페어링 감시 태스크(`0.5s` 주기) 또는 `pairing()` 응답에서 완료가 확인되면 즉시 푸시하며, 연결 해제·종료·취소·오류/경합 경로에서는 `paired`를 초기화합니다. 토큰·PSK·URL·서버 ID는 상태나 이벤트에 포함하지 않습니다. 프록시부터 업데이트한 뒤 HA 통합을 `0.19.1`으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers, LAN mDNS discovery, and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커, 실제 LAN mDNS 발견, 실제 Music Assistant는 미검증입니다.
