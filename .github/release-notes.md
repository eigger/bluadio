## Bluadio 0.20.0 · API v1

Control the current Sendspin group from Home Assistant and approved media buttons, including playback from idle. Group commands verify the connection and target. Switching away from a group requires the matching group ID. Both preemption options default to off.

Speaker reports now include queued audio duration and counters for late Sendspin chunks or mpv cache pauses. The proxy timestamps playback, AVRCP registration, reconnection and update failures.

Home Assistant와 승인된 미디어 버튼에서 현재 Sendspin 그룹을 제어하고 대기 중에도 재생을 시작할 수 있습니다. 그룹 명령은 연결과 대상을 확인하고, 그룹 재생에서 다른 소스로 전환할 때는 그룹 ID를 대조합니다. 양방향 선점은 기본으로 꺼져 있습니다.

스피커별 버퍼 잔량과 Sendspin 지연 폐기 또는 mpv 버퍼 대기 횟수를 제공합니다. 재생, 미디어 버튼 등록, 재연결 및 업데이트 실패 시각을 기록합니다.

Stop playback and back up service data. Update the proxy first, then Home Assistant to 0.20.0. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tests used simulated devices.

재생을 중지하고 서비스 데이터를 백업하세요. 프록시부터 업데이트한 뒤 HA 통합을 0.20.0으로 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 새 기능은 모의 장치로 검증했습니다.
