# Changelog

## 0.20.1 · 2027-01-03 · API v1

Adds passive hardware and software metadata (`host` on `GET /v1/state` and optional `device_info` on Bluetooth speakers, wired PipeWire outputs, and registered Bluetooth devices) without opening any additional Bluetooth/BLE/GATT connections or exposing MAC addresses. Also enriches Sendspin (Music Assistant) `ClientHello` `device_info` with `manufacturer`, `product_name`, and `software_version` (UTF-8 64-byte trimmed, omitting `mac_address` to prevent multi-speaker collisions on one proxy).

Host metadata (`/proc/device-tree/model`, DMI, `/etc/os-release`) and optional `usb.ids` are preloaded off the event loop during startup. Bluetooth metadata uses verified Bluetooth SIG Company Identifiers, GAP Appearance mappings, and BCD `bcdDevice` decoding, and MAC-like strings are filtered out in colon, hyphen, underscore, and dot formats.

추가 Bluetooth/BLE/GATT 연결이나 MAC 주소 노출 없이 수동 메타데이터(`GET /v1/state`의 `host`, 블루투스 스피커·유선 PipeWire 출력·등록 블루투스 장치의 선택적 `device_info`)를 제공합니다. Sendspin(Music Assistant) `ClientHello`의 `device_info`에도 `manufacturer`, `product_name`, `software_version`을 채워 전송합니다(UTF-8 64바이트 제한, 단일 프록시 다중 스피커 충돌 방지를 위해 `mac_address`는 제외).

호스트 메타데이터(`/proc/device-tree/model`, DMI, `/etc/os-release`)와 선택적 `usb.ids`는 시작 시 이벤트 루프 밖에서 미리 읽습니다. Bluetooth 메타데이터는 검증된 Bluetooth SIG Company ID, GAP Appearance, BCD `bcdDevice`를 사용하며 콜론·하이픈·밑줄·점 형식의 MAC 문자열을 제거합니다.

Stop playback and back up service data before updating. Update the proxy first, then Home Assistant to `0.20.3`. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with automated CI/simulated tests; real hardware and Music Assistant UI rendering remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 프록시부터 업데이트한 뒤 HA 통합을 `0.20.3`으로 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 자동 CI 및 모의 시험으로 검증했으며 실기기 및 Music Assistant 실제 UI 표시는 미검증입니다.

## 0.20.0 · 2027-01-02 · API v1

Control the current Sendspin group from Home Assistant and approved media buttons, including playback from idle. Group commands verify the connection and target. Switching away from a group requires the matching group ID. Both preemption options default to off.

Speaker reports now include queued audio duration and counters for late Sendspin chunks or mpv cache pauses. The proxy timestamps playback, AVRCP registration, reconnection and update failures.

Home Assistant와 승인된 미디어 버튼에서 현재 Sendspin 그룹을 제어하고 대기 중에도 재생을 시작할 수 있습니다. 그룹 명령은 연결과 대상을 확인하고, 그룹 재생에서 다른 소스로 전환할 때는 그룹 ID를 대조합니다. 양방향 선점은 기본으로 꺼져 있습니다.

스피커별 버퍼 잔량과 Sendspin 지연 폐기 또는 mpv 버퍼 대기 횟수를 제공합니다. 재생, 미디어 버튼 등록, 재연결 및 업데이트 실패 시각을 기록합니다.

Stop playback and back up service data. Update the proxy first, then Home Assistant to 0.20.0. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tests used simulated devices.

재생을 중지하고 서비스 데이터를 백업하세요. 프록시부터 업데이트한 뒤 HA 통합을 0.20.0으로 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 새 기능은 모의 장치로 검증했습니다.

## 0.19.1 · 2027-01-02 · API v1

Exposes `paired` (`true`/`false`/`null`) in Sendspin speaker state (`/v1/sendspin/state`) and `sendspin.state_changed` events, pushing updates immediately when the pairing watcher detects completion (`0.5s` check while a pairing window is open) or when pairing returns `status="paired"`. Clears `paired` on disconnect, teardown, cancellation, and error/race paths without leaking tokens, PSKs, URLs, or server IDs. Update the proxy first and then the Home Assistant integration to `0.19.1`.

Sendspin 스피커 상태(`/v1/sendspin/state`)와 `sendspin.state_changed` 이벤트에 `paired`(`true`/`false`/`null`)를 추가했습니다. 페어링 감시 태스크(`0.5s` 주기) 또는 `pairing()` 응답에서 완료가 확인되면 즉시 푸시하며, 연결 해제·종료·취소·오류/경합 경로에서는 `paired`를 초기화합니다. 토큰·PSK·URL·서버 ID는 상태나 이벤트에 포함하지 않습니다. 프록시부터 업데이트한 뒤 HA 통합을 `0.19.1`으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers, LAN mDNS discovery, and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커, 실제 LAN mDNS 발견, 실제 Music Assistant는 미검증입니다.

## 0.19.0 · 2027-01-02 · API v1

Adds Sendspin server mDNS discovery (`GET /v1/sendspin/discover`) and confirmed URL lookup (`POST /v1/sendspin/probe`) under `sendspin_discovery`, replaces dynamic PIN pairing with one-click one-time `PAIRING_PSK` (`SP:...`, 5-minute expiry) token pairing, and includes Sendspin playback stabilization, adaptive startup lead time, and idle/device volume sync from `#76`. Update the proxy first and then the Home Assistant integration to `0.19.0`.

Sendspin 서버 mDNS 자동 발견(`GET /v1/sendspin/discover`)과 확인 기반 주소 조회(`POST /v1/sendspin/probe`, `sendspin_discovery`)를 추가하고, 동적 PIN 대신 일회용 `PAIRING_PSK`(`SP:...`, 5분 유효) 토큰 페어링으로 전환했습니다. `#76`의 Sendspin 재생 안정화, 시작 선행 시간 자동 조정, 대기·장치 음량 동기화도 함께 포함됩니다. 프록시부터 업데이트한 뒤 HA 통합을 `0.19.0`으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers, LAN mDNS discovery, and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커, 실제 LAN mDNS 발견, 실제 Music Assistant는 미검증입니다.

## 0.18.0 · 2027-01-02 · API v1

Adds optional Sendspin automatic switching between Bluadio and Sendspin (Music Assistant) playback, dynamic pairing from Home Assistant, and local announcements over Sendspin audio. Sendspin is disabled by default and never enables on upgrade. Update the proxy first and then the Home Assistant integration to 0.18.0.

Bluadio와 Sendspin(Music Assistant) 재생 사이의 선택적 자동 전환, HA에서의 동적 페어링, Sendspin 오디오 위 로컬 안내 재생을 추가했습니다. Sendspin은 기본적으로 꺼져 있으며 업데이트해도 자동으로 켜지지 않습니다. 프록시부터 업데이트한 뒤 HA 통합을 0.18.0으로 업데이트하세요.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with simulated and interoperability tests only. Physical speakers and real Music Assistant remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 및 상호운용 시험으로만 검증했으며 실물 스피커와 실제 Music Assistant는 미검증입니다.

## 0.17.0 · 2027-01-02 · API v1

Use `media_player.play_media` with `announce: true` and `extra.announcement_mode: duck` to lower music during speech or chimes. Pausing remains the default. Update the proxy first and then the Home Assistant integration to 0.17.0. Older proxies retain their existing behavior.

`media_player.play_media`에 `announce: true`와 `extra.announcement_mode: duck`을 지정하면 안내 중 음악 볼륨을 낮춥니다. 기본값은 일시정지입니다. 프록시부터 업데이트한 뒤 HA 통합을 0.17.0으로 업데이트하세요. 구형 프록시는 기존 방식으로 동작합니다.

Stop playback and back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Verified with mpv and PipeWire virtual outputs. Physical speakers remain unverified.

재생을 중지하고 서비스 데이터를 백업하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. mpv와 PipeWire 가상 출력에서 검증했으며 실물 스피커는 미검증입니다.

## 0.16.1 · 2027-01-02 · API v1

If the connection drops during microphone setup, the integration can now cancel a request that never reached the service. A delayed copy cannot start capture later. Requests already in progress are protected. Update the service first, then the Home Assistant integration.

Back up service data and stop playback before updating. Managed installations can roll back with `~/.local/bin/bluadio rollback`. Tested with simulated devices. Physical headsets remain unverified.

마이크 설정 중 연결이 끊기면 통합이 서비스에 도착하지 않은 요청을 취소할 수 있습니다. 취소 후 요청이 늦게 도착해도 수음이 시작되지 않습니다. 이미 진행 중인 요청은 유지됩니다. 서비스를 먼저 업데이트한 뒤 Home Assistant 통합을 업데이트하세요.

업데이트 전에 서비스 데이터를 백업하고 재생을 중지하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 장치로 검증했으며 실물 헤드셋은 미확인입니다.

## 0.16.0 · 2027-01-01 · API v1

With hass-bluadio 0.16.0, Bluadio supports 626 named Linux HID keys and buttons, including digits, keypad keys and modifiers. The 64-control limit is lifted. Existing approvals stay unchanged. New input devices leave pointer movement and analog axes off. Avoid keyboards used for passwords because approved presses appear in Home Assistant Activity.

Back up service data and stop playback before updating. Before rolling back, disable input and clear expanded approvals. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated Bluetooth devices. Physical devices remain unverified.

hass-bluadio 0.16.0과 함께 사용하면 64개 제한 없이 숫자·키패드·조합 키 등 Linux HID 키와 버튼 626개를 지원합니다. 기존 승인은 유지되며 새 장치의 이동량과 아날로그 축은 기본으로 꺼져 있습니다. 허용한 키 누름이 HA 로그북에 기록되므로 비밀번호를 입력하는 키보드는 등록하지 마세요.

업데이트 전에 서비스 데이터를 백업하고 재생을 중지하세요. 복구할 때는 먼저 입력을 끄고 확장된 승인을 해제하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 Bluetooth 환경에서 검증했으며 실기기는 미확인입니다.

## 0.15.0 · 2027-01-01 · API v1

Mouse and trackball movement is optional and disabled by default. With hass-bluadio 0.14.0, add movement under Input exclusions and additions. Relative counts are summed every 250 ms by default (100–5000 ms). No screen coordinates are sent. Existing approvals are unchanged.

Back up service data and stop playback before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated Linux input and WebSockets. Physical hardware remains unverified.

마우스·트랙볼 이동량은 기본적으로 꺼져 있습니다. hass-bluadio 0.14.0의 입력 제외 및 추가에서 이동량을 선택하면 기본 250ms(100~5000ms)마다 상대 이동량 합계를 전달합니다. 화면 좌표는 전송하지 않으며 기존 승인 목록은 유지합니다.

서비스 데이터를 백업하고 재생을 중지한 후 업데이트하세요. 관리형 설치는 `~/.local/bin/bluadio rollback`으로 복구할 수 있습니다. 모의 Linux 입력과 WebSocket으로 검증했으며 실기기는 미검증입니다.

## 0.14.3 · 2027-01-01 · API v1

Tighten `scope="devices"` Bluetooth discovery filtering so only audio, HID input, or already-paired devices appear during scans.

- Require an audio hint (`A2DP Sink`, `HFP`/`HSP`, `AVRCP` UUIDs, Classic Audio `Class=0x0400`, `audio-*` icon, or BLE Audio `Appearance` `0x0840..0x087F`), HID hint (`HID`/`HOGP` UUIDs, Classic Peripheral `Class=0x0500`, `input-*` icon, or BLE HID `Appearance` `0x03C0..0x03FF`), or `Paired=true` for both public and random Bluetooth addresses in `BlueZ.update()`.
- Block unrelated public-address BLE advertisements (`ServiceData`/`ManufacturerData`), unhinted named Static Random devices, and unpaired non-audio/non-HID Classic devices.
- No Home Assistant integration update or re-pairing is required. Back up service data before updating; managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated D-Bus responses; physical BLE mouse and speaker discovery verification on Raspberry Pi is pending.

**변경 사항**

- `scope="devices"` 장치 검색 필터를 강화해 오디오 기기, HID 입력 장치, 이미 페어링된 기기만 표시되도록 수정했습니다.
- 공용(public)·랜덤(random) 주소 모두 오디오 힌트(`A2DP Sink`/`HFP`/`HSP`/`AVRCP` UUID, `Class=0x0400`, `audio-*` 아이콘, BLE Audio `Appearance` `0x0840..0x087F`), HID 힌트(`HID`/`HOGP` UUID, `Class=0x0500`, `input-*` 아이콘, BLE HID `Appearance` `0x03C0..0x03FF`), 또는 페어링(`Paired=true`) 상태가 없으면 제외합니다.
- 일반 BLE 광고(`ServiceData`/`ManufacturerData`), 힌트 없는 이름 있는 Static Random 장치, 페어링되지 않은 비오디오/비입력 클래식 장치를 차단합니다.
- HA 통합 업데이트나 기존 기기 재페어링은 필요 없습니다. 업데이트 전에 서비스 데이터를 백업하고, 필요 시 `~/.local/bin/bluadio rollback`으로 복구하세요. 모의 D-Bus로 검증했으며 실물 Raspberry Pi 확인은 남아 있습니다.

## 0.14.2 · 2027-01-01 · API v1

Fix Bluetooth device discovery for BLE HID mice, keyboards and similar peripherals when scanning with `scope="devices"`, and fix Bluetooth speaker AVRCP media button events (`Play`, `Pause`, `PlayPause`, `Stop`, `Next`, `Previous`).

- Device scans now use `Transport="auto"` with duplicate reports enabled (speaker-only `scope="audio"` scans keep `Transport="bredr"`), allow HID-hinted BLE devices (including Static Random and RPA addresses during pairing) and named Static Random devices without `ServiceData`, process follow-up `SCAN_RSP` metadata updates (`Name`, `UUIDs`, `Appearance`, `Icon`, `Class`), honor invalidated `RSSI` properties, serialize live `SetDiscoveryFilter` upgrades without losing concurrent joins or blocking retries, detect `hid_input` from BlueZ `Appearance`/`Icon`/Classic Peripheral class, and include paired BLE devices (with `hid` hints) in `bonded_devices()` and scan seeding (`bonded()` remains unchanged).
- Register a per-adapter MPRIS player (`/org/bluadio/mpris/<adapter>`) with full BlueZ capability flags (`CanPlay`, `CanPause`, `CanGoNext`, `CanGoPrevious`, `CanControl`, `Identity`, live `PlaybackStatus`), reject non-BlueZ callers with `AccessDenied`, track `org.bluez.MediaControl1.Connected` to attribute commands (`verified_source=True`) when a single device is connected on that adapter (marking multiple candidates ambiguous), and broadcast live `PlaybackStatus` updates from speaker playback state so toggle Play/Pause speakers stay in sync.
- No Home Assistant integration update or re-pairing is required. To control `media_player` playback/tracks from speaker buttons, enable **Media button behavior → Control playback and events** (`avrcp_modes: control`) in Home Assistant. Back up service data before updating. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated D-Bus responses; physical BLE mouse and speaker button verification on Raspberry Pi is pending.

**변경 사항**

- `scope="devices"` 장치 검색 시 BLE HID 마우스·키보드 등 주변기기가 발견되지 않던 문제를 수정했습니다. 장치 검색은 `Transport="auto"`(`DuplicateData=true`)를 사용하고(스피커 전용 `scope="audio"`는 기존 `Transport="bredr"` 유지), HID 힌트가 있는 BLE 장치(페어링 중 RPA 포함)와 `ServiceData`가 없는 이름 있는 Static Random 장치를 허용합니다.
- `RSSI` 이후 도착하는 `SCAN_RSP` 메타데이터(`Name`, `UUIDs`, `Appearance`, `Icon`, `Class`) 변경을 반영하고, `RSSI` 무효화 신호를 처리하며, 진행 중인 오디오 검색에 장치 검색이 합류할 때 실시간 `SetDiscoveryFilter` 전환을 직렬화·재시도 가능하게 했습니다. BlueZ `Appearance`/`Icon`/Classic Peripheral 클래스로도 `hid_input`을 감지하고 `bonded_devices()` 및 검색 초기 시드에 `hid` 힌트를 포함합니다(`bonded()` 스피커 목록은 그대로 유지).
- 블루투스 스피커 AVRCP 버튼(`Play`, `Pause`, `PlayPause`, `Stop`, `Next`, `Previous`)이 전달되지 않던 문제를 수정했습니다. 어댑터별 MPRIS 경로(`/org/bluadio/mpris/<adapter>`)에 `CanPlay`/`CanPause`/`CanGoNext`/`CanGoPrevious`/`CanControl`/`Identity`/실시간 `PlaybackStatus`를 등록하고, 비-BlueZ 호출은 `AccessDenied`로 차단하며, `org.bluez.MediaControl1.Connected`로 단일 연결 기기에서 온 명령을 검증(`verified_source=True`, 다중 기기는 모호 처리)하고, 스피커 재생 상태에 맞춰 `PlaybackStatus`를 실시간 갱신합니다.
- HA 통합 업데이트나 기존 기기 재페어링은 필요 없습니다. 버튼으로 `media_player` 재생/곡 이동을 제어하려면 HA에서 **미디어 버튼 동작 → 재생 제어와 이벤트**(`control`)를 켜세요. 업데이트 전에 서비스 데이터를 백업하고, 필요 시 `~/.local/bin/bluadio rollback`으로 복구하세요. 모의 D-Bus로 검증했으며 실물 BLE 마우스·스피커 버튼·Raspberry Pi 확인은 남아 있습니다.

## 0.14.1 · 2027-01-01 · API v1

Fix repeated Bluetooth proxy scan failures on BlueZ. When active discovery returns `InProgress`, Bluadio tries once to release its own discovery session. If release cannot be confirmed, it blocks further starts. Other applications keep their discovery sessions. No Home Assistant integration update or re-pairing is required.

Back up service data and stop playback before updating. If the proxy still reports `outcome_unknown` after the next refresh, restart the service. Managed installations can revert with `~/.local/bin/bluadio rollback`. Tested with simulated D-Bus responses. Raspberry Pi verification is pending.

## 0.14.0 · 2027-01-01 · API v1

Use hass-bluadio 0.12.0 with 0.14.0 · 2027-01-01 for same-headset Assist during playback. Allow microphone capture and profile switching only on an approved headset. The controller can suspend a fully received, seekable track up to 8 MiB when the service reports `finite_headset_resume` and the track is ready. Only a previously playing track can resume after confirmed output recovery and a successful response. Pause, stop or a changed connection cancels automatic resumption. For other sources, stop playback first. On failure check `bluadio doctor`, reconnect the original headset and check its state before requesting recovery. Never repeat an unconfirmed command.

Back up service data before updating. For managed installations use `~/.local/bin/bluadio rollback` to revert. Ethernet improved playback with BLE scanning in a user report. Long sessions and physical headset switching remain unverified.

## 0.13.0 · 2027-01-01 · API v1

- Register Bluetooth devices, monitor battery levels, receive AVRCP and HID events, and learn button gestures.
- Control device volume on the active Bluetooth route. MPV remains the default. Selecting a different control leaves both gains unchanged.
- Capture audio from an approved HFP/HSP headset. Using the same headset for playback and capture requires device consent and a confirmed pause. Playback never resumes automatically.
- Check readiness with `bluadio doctor`. New Home Assistant controls require a compatible integration. Physical headset and end-to-end HA testing remain outstanding.

**Upgrade and rollback** — The database moves from schema 6 to 7. Back up service data before updating. For managed updates use `~/.local/bin/bluadio rollback` to return to the previous version. Replacing only the binary leaves an incompatible database. Older versions cannot retain the new device records.

**변경 사항**

- Bluetooth 장치 등록, 배터리 조회, AVRCP·HID 이벤트와 버튼 학습을 지원합니다.
- 재생 중인 Bluetooth 장치의 음량을 조절할 수 있습니다. 기본 제어는 MPV이며 제어 대상을 바꾸는 순간에는 음량이 변하지 않습니다.
- 승인한 HFP/HSP 헤드셋의 마이크를 사용할 수 있습니다. 같은 헤드셋에서 재생과 수음을 전환하려면 장치별 동의와 일시정지 확인이 필요합니다. 재생은 자동으로 재개되지 않습니다.
- `bluadio doctor`로 준비 상태를 확인하세요. HA에서 새 기능을 사용하려면 이를 지원하는 통합 버전이 필요합니다. 실기기 및 HA 연동 검증은 남아 있습니다.

**업데이트와 복구** — DB 스키마가 6에서 7로 변경됩니다. 업데이트 전에 서비스 데이터를 백업하세요. 내장 업데이트로 설치했다면 `~/.local/bin/bluadio rollback`으로 이전 버전으로 돌아가세요. 실행 파일만 교체하면 구버전에서 DB를 열 수 없습니다. 구버전에는 신규 장치 등록 정보가 유지되지 않습니다.

## 0.12.0 · 2026-12-31 · API v1

- Update both Bluadio v0.12.0 and hass-bluadio 0.11.0 for the new BLE settings. Automatic scanning listens passively when supported and briefly switches to active scanning on Home Assistant requests. Otherwise it uses active scanning.
- Choose 1–8 BLE connection slots per adapter (default 1). Allowing connections to all BLE devices requires an explicit choice. Updating preserves existing address restrictions.
- The BLE proxy stays off by default. Multiple connections are experimental. Use Ethernet for the proxy. Wi-Fi with built-in Bluetooth on Raspberry Pi can interrupt playback. If playback stalls, disable the BLE proxy and restart playback.

- 새 BLE 설정을 사용하려면 Bluadio v0.12.0과 hass-bluadio 0.11.0을 함께 업데이트하세요. 자동 스캔은 수동 스캔이 지원되면 평소에는 광고만 듣고 Home Assistant 요청 시 잠시 활성 스캔합니다. 수동 스캔이 지원되지 않으면 활성 스캔합니다.
- 어댑터별 BLE 연결 슬롯을 1~8개로 설정할 수 있습니다. 기본값은 1개입니다. 모든 BLE 기기 연결은 직접 허용해야 하며 업데이트해도 기존 주소 제한은 유지됩니다.
- BLE 프록시는 기본 꺼짐이며 다중 연결은 실험적입니다. 프록시는 유선랜을 권장합니다. 라즈베리 파이에서 Wi-Fi와 내장 Bluetooth를 함께 쓰면 재생이 끊길 수 있습니다. 끊기면 BLE 프록시를 끄고 다시 재생하세요.

## 0.11.0 · 2026-12-31 · API v1

- Add optional Home Assistant BLE proxy support via API v1 (`ble_proxy` capability, off by default for new and existing installs). Works with hass-bluadio 0.9.0; older Home Assistant integrations continue audio playback unchanged.
- Use a separate BlueZ D-Bus LE discovery session with per-adapter roles (`disabled`, `audio_only`, `ble_only`, `dual`), scan mode selection, separate connection opt-in, per-address/address-type approval, and an experimental single-slot limit.
- Track service-owned Just Works pairing records separately so existing OS bonds and other apps' connections are preserved, invalidate stale sessions/handles immediately on re-enrollment or revocation, keep unknown GATT/connect outcomes quarantined without repeating mutating commands, and fail closed when persisting BLE configuration fails (`storage_error`).
- Tested with simulated Bluetooth, private D-Bus, and virtual MPV+PipeWire playback (plus short single-adapter observation). Long-run A2DP+BLE coexistence and physical GATT writes, notifications, and pairing are not yet verified.

- API v1 기반 선택적 Home Assistant BLE 프록시 기능(`ble_proxy`)을 추가합니다(신규·기존 설치 모두 기본 꺼짐). hass-bluadio 0.9.0과 함께 사용하며, 구버전 HA 통합도 오디오 재생을 그대로 유지합니다.
- 별도 BlueZ D-Bus LE 검색 세션을 사용해 어댑터별 역할(`disabled`, `audio_only`, `ble_only`, `dual`), 검색 방식, 별도 연결 허용, 주소·유형별 승인, 실험적 단일 슬롯 제한을 지원합니다.
- 서비스가 생성한 Just Works 페어링만 기록해 기존 OS 페어링과 다른 앱의 연결을 보존하고, 재등록·폐기 시 기존 세션과 핸들을 즉시 무효화하며, 결과 불명 변경 명령과 연결은 중복 실행 없이 격리합니다. 설정 저장 실패 시 권한 확대 없이 안전하게 차단(`storage_error`)합니다.
- 모의 Bluetooth, 사설 D-Bus, 가상 MPV+PipeWire 재생으로 검증했습니다(단기 단일 어댑터 관측 포함). 장시간 A2DP+BLE 병행 운용과 실기기 GATT 쓰기·알림·페어링은 아직 확인하지 않았습니다.

## 0.10.0 · 2026-12-31 · API v1

- Add x86_64 (amd64) builds for PCs with Debian 13, Ubuntu 24.04 or newer. Each release now carries an ARM64 and an x86_64 archive, and the same install line picks the right one. API v1 and ARM64 updates are unchanged. Not yet tested with physical speakers on x86_64.

- Debian 13, Ubuntu 24.04 이상의 x86_64(amd64) PC용 빌드를 추가합니다. 릴리스마다 ARM64와 x86_64 압축 파일을 제공하며 같은 설치 명령이 맞는 파일을 고릅니다. API v1과 ARM64 업데이트는 바뀌지 않습니다. x86_64에서 실제 스피커로는 아직 확인하지 않았습니다.

## 0.9.0 · 2026-12-31 · API v1

- With **Keep Bluetooth connected** off, disconnect a speaker that connects by itself, for example when switched on, after about 10 to 15 seconds without sound. Speakers playing audio or a call from another app stay connected. A speaker that keeps connecting is disconnected at most 3 times in 10 minutes. API v1 is unchanged. Tested with simulated Bluetooth, not yet with physical speakers.

- **블루투스 연결 유지**를 끈 스피커가 전원을 켤 때처럼 스스로 연결하면 약 10~15초 동안 소리가 없을 때 연결을 끊습니다. 다른 앱의 음악이나 통화 소리가 나는 스피커는 그대로 둡니다. 계속 다시 연결하는 스피커는 10분에 3번까지만 끊습니다. API v1은 바뀌지 않았습니다. 모의 Bluetooth로 시험했으며 실제 스피커로는 아직 확인하지 않았습니다.

## 0.8.0 · 2026-12-31 · API v1

- Use USB DAC, AUX and HDMI outputs as speakers. Select a preferred Bluetooth codec or wired audio format and check the negotiated output.
- Inspect Bluetooth delay reporting in `bluadio doctor`, `debug` and `monitor`. API v1 adds optional speaker field `a2dp_delay` for hass-bluadio 0.7.0. Playback timing is unchanged.

- USB DAC, AUX, HDMI 출력을 스피커로 사용할 수 있습니다. Bluetooth 코덱이나 유선 오디오 형식을 선택하고 실제 적용 결과를 확인하세요.
- `bluadio doctor`, `debug`, `monitor`에서 Bluetooth 지연 보고를 확인할 수 있습니다. hass-bluadio 0.7.0과 함께 사용하면 HA에서도 현재 보고값을 볼 수 있습니다. 재생 시점은 바꾸지 않습니다.

## 0.7.1 · 2026-12-31 · API v1

- Report the real Bluetooth connection of idle speakers. A speaker kept connected with `keep_connected` stayed `connected` after it was switched off or its adapter was unplugged. Changes are announced with `speaker.updated` within about 5 seconds, and a lasting BlueZ outage is reported as `disconnected`. Connecting, disconnecting and playback are unchanged.

## 0.7.0 · 2026-12-30 · API v1

- Add per-speaker `keep_connected` option (default `false` in the service API for backwards compatibility). When enabled, pairing, natural playback end, `stop`, and `DELETE /v1/leases/{lease_id}` stop MPV and release the lease while keeping Bluetooth connected. Explicit `disconnect=true`, `cmd="disconnect"`, `cmd="switch_to"`, disabling `keep_connected` while idle, and cancelled pairings still disconnect.
- On single-connection adapters where `connect()` fails with `disconnected`, disconnect idle connected peer speakers on the same adapter within the remaining connect deadline and retry once.
- Remove periodic background auto-scanning from `Scans.tick()`. Keep `PUT /v1/discovery` for API v1 compatibility (validating the boolean and always storing/returning `{"enabled": false}`), and report `"discovery_enabled": false`.

## 0.6.1 · 2026-12-30 · API v1

- Verify A2DP connection before saving a pairing and include already-paired speakers in manual scans (labeled `paired: true`).
- Fall back to `Device1.Disconnect()` when `DisconnectProfile(A2DP Sink)` leaves a multi-profile speaker connected, and extend `drain()` disconnect timeout to 12 seconds.
- Treat `org.bluez.Error.AlreadyConnected` from the active BlueZ owner on `ConnectProfile` as success so auto-reconnecting speakers can start playback cleanly.
- Add a service-restart regression test verifying interrupted `active` leases drain and confirm release after transient disconnect errors.
- Report monotonic update progress percentage (`progress`: 0–95% while pending/installing, `null` when idle or terminal) in update status and throttled `update.updated` events, keeping progress reporting non-fatal after `stage()` commits.
- Reorganize the README.

## 0.6.0 · 2026-12-30 · API v1

- Check for updates every 6 hours instead of every 24, and within 30 seconds of starting. Home Assistant no longer shows **Unknown** for up to 10 minutes after an update.
- Add `POST /v1/update/check`, so a refresh in Home Assistant checks for a new release at once. Report when the last check succeeded and whether the latest one failed. A failed check keeps the last result.

## 0.5.0 · 2026-12-30 · API v1

- Report normal track completion for automatic queue advance. Integration 0.3.0 can pause music for speech and restore it afterwards.
- Add Flat, Voice and Bass sound modes. Older clients keep the original playback behavior.
- Report failed seeks without releasing the playback lease. Notify clients when seeking becomes available or unavailable.

## 0.4.0 · 2026-12-30 · API v1

- Add the `seek` command, so Home Assistant can move within a track. This needs integration 0.2.0. Any position works once the whole file has been received, usually within seconds. Of a very long file only the part around the current position is kept. A position outside it is refused and playback continues.
- Keep up to 32 MiB of what has been played, on top of the 32 MiB buffer. Only long files use more memory than before.

## 0.3.1 · 2026-12-30 · API v1

- Home Assistant can install updates without a special enrollment code. Existing registrations work as they are, with integration 0.1.5. As before, only newer releases signed with the project key are installed, and only when you choose to.
- `bluadio enroll --allow-update` is no longer needed. The option is accepted and changes nothing.

## 0.3.0 · 2026-12-30 · API v1

- Report the playback position and duration, so Home Assistant can show progress. This needs integration 0.1.4. MP3, WAV, OGG and AAC do not state a reliable length, so their duration appears once the whole file has been received, usually within seconds. For very long files that is later. A live source has none.
- Buffer up to 32 MiB of a track instead of 8 MiB.
- `bluadio enroll` says how to let Home Assistant install updates.

## 0.2.1 · 2026-12-30 · API v1

- Allow 20 seconds instead of 3 for the player to start. A slow first start ended playback with `timeout` although the speaker was connected.
- The log names the step at which playback timed out.

## 0.2.0 · 2026-12-30 · API v1

- Check a speaker without Home Assistant. `bluadio scan`, `pair`, `speakers`, `connect`, `test`, `play`, `stop` and `remove` work in a terminal on the device. `test` plays three notes and disconnects.
- `bluadio logs` shows the service log and `bluadio monitor` shows Bluetooth and speaker events live. `bluadio debug` prints one report without speaker names or whole addresses.
- Terminal commands and Home Assistant never use one adapter at the same time. The second one gets `busy`.
- The log names the reason when a speaker is released because Home Assistant stopped renewing it.
- Cancelling a pairing stops it at once instead of after up to 32 seconds.

## 0.1.2 · 2026-12-30 · API v1

- Pairing no longer fails with `bond_missing` when you approve a speaker more than about 30 seconds after a search. The service searches for that speaker again for up to 12 seconds. Keep it in pairing mode.
- Stop a pairing that takes longer than 32 seconds and check that it ended, so the adapter stays usable.
- Wait up to 5 seconds for a speaker that names its audio service only after pairing.
- Write the Bluetooth reason for a failed pairing or connection to the journal, without the address.

## 0.1.1 · 2026-12-30 · API v1

- The one-line installer offers to install missing system packages with sudo. It changes nothing unless you agree, and still only prints the command without a terminal.
- Accept folders such as `~/.config` that only your own private group may write to, as on Raspberry Pi OS. If other accounts can write to them, offer to fix it.
- Lift a Bluetooth software block during installation and turn the adapter on when the service starts or a search is requested. An adapter you turn off later stays off until you search, and while another adapter is on.
- Report a switched-off adapter as `powered_off` in the API and `bluadio doctor`. A search without a usable adapter returns `adapter_unavailable` instead of `busy`.
- Check the system and the release signature before asking about packages.

## 0.1.0 · 2026-12-30 · API v1

- First signed release. The installer checks the signature before it unpacks anything.
- Update and roll back with `bluadio update` and `bluadio rollback`, or from Home Assistant after enrolling with `--allow-update`.
- Requires glibc 2.39, as in Debian 13, Raspberry Pi OS 13 or Ubuntu 24.04. Debian 12 is refused before anything changes.

A beta cannot update itself. Stop playback, run `~/.local/bin/bluadio uninstall --keep-data`, install 0.1.0 and reauthenticate the proxy in Home Assistant. Not yet tested on real hardware.

## 0.1.0b1 · 2026-12-30 · API v1

- Register one or more Linux proxies with Home Assistant over HTTPS and WebSocket. Revoke access locally.
- Approve a speaker before pairing and choose its route. Playback stops when the selected output disappears.
- Install a per-user Linux service and remove it with optional settings retention.
- Install or remove with one pasted line, without git. The address stays the same for every version. The beta script accepts only the file it was packed with. Signed releases will be checked with a public key.
- Name the exact command to run when a system does not allow startup without login.
- Test signed updates and rollback with disposable keys. Development builds have no production feed.
- License the source under MIT.
- Pack the ARM64 program with third-party license texts. This beta is unsigned, cannot update itself and has not been tested on real hardware.

Preserve the existing data and state directories when testing reinstalls. Re-enroll after uninstall, including with `--keep-data`.
