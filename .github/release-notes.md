## Bluadio 0.15.0 · API v1

Mouse and trackball movement is optional and disabled by default. With hass-bluadio 0.14.0, add movement under Input exclusions and additions. Relative counts are summed every 250 ms by default (100–5000 ms). No screen coordinates are sent. Existing approvals are unchanged.

Back up service data and stop playback before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated Linux input and WebSockets. Physical hardware remains unverified.

마우스·트랙볼 이동량은 기본적으로 꺼져 있습니다. hass-bluadio 0.14.0의 입력 제외 및 추가에서 이동량을 선택하면 기본 250ms(100~5000ms)마다 상대 이동량 합계를 전달합니다. 화면 좌표는 전송하지 않으며 기존 승인 목록은 유지합니다.

서비스 데이터를 백업하고 재생을 중지한 후 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 Linux 입력과 WebSocket으로 검증했으며 실기기는 미검증입니다.
