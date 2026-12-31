## What’s new · 변경 사항

- Update both Bluadio v0.12.0 and hass-bluadio 0.11.0 for the new BLE settings. Automatic scanning listens passively when supported and briefly switches to active scanning on Home Assistant requests. Otherwise it uses active scanning.
- Choose 1–8 BLE connection slots per adapter (default 1). Allowing connections to all BLE devices requires an explicit choice. Updating preserves existing address restrictions.
- The BLE proxy stays off by default. Multiple connections are experimental. Use Ethernet for the proxy. Wi-Fi with built-in Bluetooth on Raspberry Pi can interrupt playback. If playback stalls, disable the BLE proxy and restart playback.

- 새 BLE 설정을 사용하려면 Bluadio v0.12.0과 hass-bluadio 0.11.0을 함께 업데이트하세요. 자동 스캔은 수동 스캔이 지원되면 평소에는 광고만 듣고 Home Assistant 요청 시 잠시 활성 스캔합니다. 수동 스캔이 지원되지 않으면 활성 스캔합니다.
- 어댑터별 BLE 연결 슬롯을 1~8개로 설정할 수 있습니다. 기본값은 1개입니다. 모든 BLE 기기 연결은 직접 허용해야 하며 업데이트해도 기존 주소 제한은 유지됩니다.
- BLE 프록시는 기본 꺼짐이며 다중 연결은 실험적입니다. 프록시는 유선랜을 권장합니다. 라즈베리 파이에서 Wi-Fi와 내장 Bluetooth를 함께 쓰면 재생이 끊길 수 있습니다. 끊기면 BLE 프록시를 끄고 다시 재생하세요.

[Installation](https://github.com/eigger/bluadio#first-run) · [설치 안내](https://github.com/eigger/bluadio/blob/main/README.ko.md#첫-실행)
