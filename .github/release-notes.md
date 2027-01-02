## Bluadio 0.16.1 · API v1

If the connection drops during microphone setup, the integration can now cancel a request that never reached the service. A delayed copy cannot start capture later. Requests already in progress are protected. Update the service first, then the Home Assistant integration.

Back up service data and stop playback before updating. Managed installations can roll back with `~/.local/bin/bluadio rollback`. Tested with simulated devices. Physical headsets remain unverified.

마이크 설정 중 연결이 끊기면 통합이 서비스에 도착하지 않은 요청을 취소할 수 있습니다. 취소 후 요청이 늦게 도착해도 수음이 시작되지 않습니다. 이미 진행 중인 요청은 유지됩니다. 서비스를 먼저 업데이트한 뒤 Home Assistant 통합을 업데이트하세요.

업데이트 전에 서비스 데이터를 백업하고 재생을 중지하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 장치로 검증했으며 실물 헤드셋은 미확인입니다.
