## Bluadio 0.16.0 · API v1

With hass-bluadio 0.16.0, Bluadio supports 626 named Linux HID keys and buttons, including digits, keypad keys and modifiers. The 64-control limit is lifted. Existing approvals stay unchanged. New input devices leave pointer movement and analog axes off. Avoid keyboards used for passwords because approved presses appear in Home Assistant Activity.

Back up service data and stop playback before updating. Before rolling back, disable input and clear expanded approvals. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated Bluetooth devices. Physical devices remain unverified.

hass-bluadio 0.16.0과 함께 사용하면 64개 제한 없이 숫자·키패드·조합 키 등 Linux HID 키와 버튼 626개를 지원합니다. 기존 승인은 유지되며 새 장치의 이동량과 아날로그 축은 기본으로 꺼져 있습니다. 허용한 키 누름이 HA 로그북에 기록되므로 비밀번호를 입력하는 키보드는 등록하지 마세요.

업데이트 전에 서비스 데이터를 백업하고 재생을 중지하세요. 복구할 때는 먼저 입력을 끄고 확장된 승인을 해제하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 Bluetooth 환경에서 검증했으며 실기기는 미확인입니다.
