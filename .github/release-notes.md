## Bluadio 0.17.0 · API v1

Use `media_player.play_media` with `announce: true` and `extra.announcement_mode: duck` to lower music during speech or chimes. Pausing remains the default. Update the proxy first and then the Home Assistant integration to 0.17.0. Older proxies retain their existing behavior.

`media_player.play_media`에 `announce: true`와 `extra.announcement_mode: duck`을 지정하면 안내 중 음악 볼륨을 낮춥니다. 기본값은 일시정지입니다. 프록시부터 업데이트한 뒤 HA 통합을 0.17.0으로 업데이트하세요. 구형 프록시는 기존 방식으로 동작합니다.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with mpv and PipeWire virtual outputs. Physical speakers remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. mpv와 PipeWire 가상 출력에서 검증했으며 실물 스피커는 미검증입니다.
