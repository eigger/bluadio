## Bluadio 0.18.0 · API v1

Adds optional Sendspin automatic switching between Bluadio and Sendspin (Music Assistant) playback, dynamic pairing from Home Assistant, and local announcements over Sendspin audio. Sendspin is disabled by default and never enables on upgrade. Update the proxy first and then the Home Assistant integration to 0.18.0.

Bluadio와 Sendspin(Music Assistant) 재생 사이의 선택적 자동 전환, HA에서의 동적 페어링, Sendspin 오디오 위 로컬 안내 재생을 추가했습니다. Sendspin은 기본적으로 꺼져 있으며 업데이트해도 자동으로 켜지지 않습니다. 프록시부터 업데이트한 뒤 HA 통합을 0.18.0으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커와 실제 Music Assistant는 미검증입니다.
