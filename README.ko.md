# Bluadio

[![CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eigger/bluadio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/eigger/bluadio)](https://github.com/eigger/bluadio/releases)
[![Python](https://img.shields.io/badge/python-%3E%3D3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/github/license/eigger/bluadio)](https://github.com/eigger/bluadio/blob/main/LICENSE)

Linux 호스트를 통해 Home Assistant 미디어를 블루투스 스피커 또는 유선 출력으로 재생합니다.

[English](README.md) · **한국어**

개발 중에는 Bluadio 서비스를 먼저 업데이트한 뒤 Home Assistant 통합을 업데이트하세요. 이 문서는 현재 기능을 기준으로 합니다. 버전별 호환성과 마이그레이션은 첫 정식 릴리스부터 관리합니다.

## 필요한 환경

- 64비트 ARM(arm64) 또는 Intel/AMD(amd64)의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상. amd64에서는 실제 스피커로 아직 확인하지 않았습니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다.
- 유선 출력 또는 Classic Bluetooth 어댑터와 A2DP 스피커.
- 유선랜 연결을 권장합니다. 라즈베리 파이 같은 보드는 Wi-Fi와 Bluetooth가 칩 하나를 함께 쓰므로 Wi-Fi에서는 재생이 멈추거나 끊길 수 있습니다. Wi-Fi를 써야 한다면 5GHz를 권장합니다.
- Home Assistant 2026.8.0 이상과 [Bluadio 통합](https://github.com/eigger/hass-bluadio).

## 첫 실행

root가 아닌 오디오 사용자로 SSH 접속해 한 줄을 붙여 넣습니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

안내에 따라 누락된 패키지 설치와 로그인 전 시작을 승인합니다. 오디오 패키지를 새로 설치했다면 다시 로그인한 뒤 같은 명령을 실행합니다. 설치 시 블루투스 차단이 해제되며 서비스가 어댑터를 켤 수 있습니다.

Bluadio는 모든 IPv4 인터페이스에서 TCP 8787 포트를 사용합니다. 신뢰하는 내부망에서만 접근을 허용하세요.

## Home Assistant 연결

1. HACS에서 [통합을 설치](https://github.com/eigger/hass-bluadio/blob/main/README.ko.md#installation)하고 Home Assistant를 다시 시작합니다. 호스트에서 접근할 수 있는 내부 URL을 설정합니다.
2. **설정 → 기기 및 서비스**에서 Bluadio를 추가합니다. 설치 화면의 HTTPS 주소와 SHA-256 지문을 확인하고 일회용 코드를 입력합니다.
3. **스피커 추가**에서 블루투스 스피커나 유선 출력(USB DAC, AUX, HDMI)을 선택하고 **생성**을 누릅니다.
4. 음량을 낮춘 뒤 **미디어**에서 플레이어와 파일을 선택합니다.

코드는 10분 후 만료됩니다. `~/.local/bin/bluadio enroll`로 재발급합니다. 지문이 바뀌면 등록을 멈추고 호스트에서 직접 확인합니다. 기존 접근 권한을 폐기하려면 `~/.local/bin/bluadio revoke`를 실행하고 다시 등록합니다.

[재생과 음질 설정](https://github.com/eigger/hass-bluadio/blob/main/GUIDE.ko.md) · [호스트 설정과 명령어](INSTALL.ko.md)

## 한 헤드셋으로 듣고 말하기

A2DP 출력과 HFP/HSP 마이크를 모두 지원하는 헤드셋에서 사용합니다. 서비스에 PipeWire와 WirePlumber가 필요합니다. 전환 중에는 같은 어댑터의 다른 재생과 캡처를 시작할 수 없습니다.

1. 연동 클라이언트에서 장치를 등록하거나 `PUT /v1/devices/{id}/config`로 설정합니다. 기존 기능을 유지하면서 `audio_output`과 `audio_input`을 포함하고 `same_headset_switching`을 `true`로 지정합니다. 설정 변경에는 새 `request_id`, 증가한 `config_revision`, 현재 `reconnect_policy`를 보냅니다.
2. 재생을 일시정지하고 출력 임대를 반환한 뒤 `POST /v1/audio-input/sessions`에 새 `request_id`, `device_id`, `same_headset: true`, `pause_confirmed: true`를 보냅니다. 일시정지 확인만으로 활성 임대가 해제되지는 않습니다.
3. 캡처를 종료한 뒤 `output_ready`를 확인합니다. 복구에 실패하면 원래 헤드셋을 다시 연결하고 `restore_failed` 상태에서 `POST /v1/devices/{id}/restore-output`에 새 `request_id`를 보냅니다. 임대를 반환한 경우 직접 재생해야 합니다.

자동 전환을 끄려면 캡처를 종료하고 장치 설정의 `same_headset_switching`을 `false`로 변경합니다. 페어링은 유지됩니다.

## Bluetooth 장치 음량 조절

기본 음량 조절은 MPV를 사용합니다. 장치 자체 음량을 바꾸려면 등록한 장치에서 AVRCP를 켜고 재생 중 `GET /v1/state`의 `device_volume` 지원 여부와 장치의 `avrcp_volume.write_enabled`를 확인하세요. 장치 음량은 다음 재생에도 남을 수 있으므로 낮은 값부터 시작하세요.

연동 클라이언트는 기존 재생 임대의 `volume_set` 명령에 `args`로 `{"volume_axis":"device","volume":0.1,"connection_epoch":"현재 연결 값"}`을 보냅니다. 처음에는 예시 값 대신 현재 `avrcp_volume.volume`을 보내 장치를 선택합니다. 이때 양쪽 음량은 그대로 유지됩니다. 성공 후 같은 제어 대상과 연결 값으로 원하는 음량을 보냅니다. MPV로 돌아갈 때는 `volume_axis`를 생략하고 현재 `speaker.volume`을 보낸 뒤 다음 명령에서 조절하세요. 선택과 동시에 음량을 바꾸면 `volume_axis_locked`로 거절합니다. 음소거는 유지됩니다. `202` 응답 후 `command.finished`와 장치 상태를 확인하세요. 결과가 불명확하면 명령을 반복하지 말고 상태를 새로 읽으세요.

[헤드셋과 장치 음량 확인](INSTALL.ko.md#헤드셋과-장치-음량-확인)

## 복구와 제거

- `~/.local/bin/bluadio status`와 `~/.local/bin/bluadio doctor`로 진단합니다. 시작 실패 시 `~/.local/bin/bluadio logs`를 확인합니다.
- 설치가 중단됐다면 같은 줄이나 같은 실행 파일로 다시 설치합니다.
- 재생이 끊기면 스피커 전원과 선택 경로, PipeWire 상태를 확인합니다. 기본 출력으로 자동 전환하지 않습니다.

## 선택 기능: Bluetooth 프록시 (실험적)

Bluadio는 Home Assistant용 선택 기능 BLE 프록시(`ble_proxy`, API v1)를 제공하며 신규·기존 설치 모두 **기본값은 꺼짐**입니다. Home Assistant 통합 옵션에서 켜면 별도 D-Bus 연결(BlueZ)을 통해 BLE 광고와 선택적으로 주소 등록 없는 GATT 연결(어댑터당 1~8개, 기본 1개)을 처리하며 기존 Classic 오디오 검색과 분리됩니다. 겸용 조합은 아직 장시간 검증이 완료되지 않은 실험적 기능이므로 오디오 끊김이 발생하면 옵션을 끄기만 하면 재생을 다시 시작하지 않고 오디오 전용으로 돌아갑니다.

재생을 정지하고 Home Assistant에서 해당 프록시를 삭제한 뒤 서비스를 제거합니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

`~/.local/bin/bluadio uninstall`도 같은 작업을 합니다. 기기 ID와 검색 설정을 유지하려면 어느 쪽이든 `--keep-data`를 붙입니다. 인증 정보는 삭제되고 공유 패키지, 페어링, 로그인 전 시작 설정은 남습니다.

[개발과 테스트](CONTRIBUTING.md) · [보안](SECURITY.md) · [변경 내역](CHANGELOG.md) · [제3자 소프트웨어](THIRD_PARTY.md) · [MIT 라이선스](LICENSE)

## 재생 중 Assist

마이크 요청 도중 연결이 끊기면 원래 프록시를 다시 연결하고 통합이 요청 결과를 조회하도록 기다리세요. `audio_input_cancel_missing` 지원 서비스에서는 통합이 미수신 요청의 지연 실행을 차단할 수 있습니다. 이미 진행 중인 요청은 이 동작으로 취소되지 않습니다. 문제가 지속되면 양쪽 버전과 원래 장치의 출력 상태를 확인하세요.

재생 중 같은 헤드셋에서 Assist를 사용하려면 해당 헤드셋의 마이크와 프로필 전환을 각각 허용하세요. 서비스가 `finite_headset_resume`을 제공하고 준비가 확인된 경우 완전히 수신된 8 MiB 이하의 탐색 가능한 곡을 보존합니다. 출력 복구와 응답 성공을 확인한 뒤 원래 재생 중이던 곡만 재개합니다. 일시정지·정지 또는 연결 변경 시 자동 재개하지 않습니다. 나머지 음원은 먼저 정지하세요. 실패하면 `bluadio doctor`로 상태를 확인하고 원래 헤드셋을 다시 연결하세요. 복구를 요청하기 전에 상태를 확인하고 결과가 불명확한 명령은 반복하지 마세요.

### Bluetooth HID

새 입력 장치는 등록 설정 저장 시 표준 키·버튼과 휠을 허용합니다. 마우스·트랙볼 상대 이동량과 게임패드 아날로그 축은 기본 제외됩니다. 방향 패드는 기본 허용합니다. **입력 장치 → 구성 → 장치 → 키 및 버튼 설정**에서 필요한 이동량이나 축만 추가하거나 키를 제외하세요. 기존 승인과 비활성 상태는 유지됩니다.

## Sendspin 자동 전환 (선택 기능)

Sendspin은 **기본 꺼짐**이며 시작이나 업데이트 시 자동으로 켜지지 않습니다. Home Assistant에서 승인한 서버(`ws://` 또는 `wss://` 주소 및 서버 ID; `sendspin_discovery` 지원 프록시는 `GET /v1/sendspin/discover`, `POST /v1/sendspin/probe`로 mDNS 자동 발견과 확인 기반 주소 조회 제공)와 스피커별 단일 수신 경로를 지정합니다. 대기 중인 서버 연결은 재생 임대를 잡지 않으며 불투명한 영속 UUID 클라이언트 ID를 사용합니다. 양방향 선점은 기본 꺼짐이며, 허용해도 그룹 재생·범위 불명·일시정지·안내 방송·통화/마이크 수음·정리 중 상태·`keep_connected`가 꺼진 경로는 항상 보호합니다. 실행 시 단일 대상임이 확인되지 않으면 그룹 제어 명령을 차단합니다. `mpv`와 PipeWire가 있는 프록시는 `sendspin_local_announce`를 광고하여 Sendspin PCM 음량을 자동으로 낮췄다가 복구하며 같은 출력 장치에 로컬 TTS·알림음을 혼합합니다. 비활성화하거나 제거해도 기존 Bluetooth 페어링과 Music Assistant 엔티티는 유지됩니다.

승인된 Sendspin 수신기가 연결되어 준비된 상태에서는 대기 중에도 HA와 Music Assistant 간에 개별 음량과 음소거 변경이 전달됩니다. 기본 음량은 재생 소프트웨어에서 조절합니다. 스피커 버튼과 연동하려면 음량을 낮춘 뒤 재생 중에 **물리 음량 동기화**를 켜고 첫 사용 시 HA의 **설정 → 시스템 → 수리**에서 확인하세요. 이 선택은 현재 재생 세션에만 적용되고 음소거는 소프트웨어에서 유지됩니다. `buffer_overflow`가 반복되면 재생을 멈추고 프록시를 업데이트한 뒤 서버가 다시 연결되면 재생하세요. Bluetooth 페어링은 유지하세요.

안내 중 스피커를 음소거하면 안내도 종료됩니다. 음소거를 풀어도 중단된 안내는 다시 재생되지 않습니다. 재생이 바뀌어 안내가 취소되면 현재 출력과 재생 상태를 확인한 뒤 필요한 경우에만 새로 요청하세요.

승인한 서버가 페어링을 요구하면 Home Assistant의 스피커별 오디오 메뉴에서 **Sendspin 서버와 페어링**을 선택해 일회용 페어링 토큰(`SP:...`, 5분 유효)을 즉시 발급받으세요. 이 토큰을 Music Assistant의 스피커 페어링 화면에 붙여넣으면 됩니다. 같은 탭에서 이동해도 토큰이 유지되므로 Home Assistant 창을 닫아도 됩니다. 페어링 완료·만료·연결 해제·명시적 취소 즉시 프록시는 토큰을 폐기합니다. 오프라인에서 Sendspin을 껐다면 프록시를 다시 연결하고 설정이 동기화된 뒤 제거하세요.

현재 Sendspin 규격(`1.0.0-rc3`)의 `group/update`에는 그룹 구성원 수가 없습니다. 따라서 이전에 선점이나 Music Assistant 안내 방송 위임을 설정해 두었더라도 단일 스피커 범위를 확인할 수 없어 계속 차단되며, Home Assistant에서는 해당 옵션을 기본으로 숨깁니다. 소스를 바꾸려면 기존 앱에서 재생을 정지하고 스피커가 유휴 상태가 된 뒤 다른 앱에서 시작하세요. 시작 요청이 거절되면 Home Assistant와 프록시의 연결을 확인하고 준비 상태로 돌아온 뒤 다시 시작하세요.

서버가 오디오 일부를 취소하면 청크 시작 시각을 기준으로 처리합니다. 취소된 청크를 버리려고 출력을 재시작하면 취소 지점 직전 소리도 잠시 끊길 수 있습니다. 스피커에 이미 전달된 소리는 계속 들릴 수 있습니다.

Sendspin PCM(16bit, 44.1/48kHz) 재생 시 서버 시각과 BlueZ A2DP 보고 지연(보고 시 + PipeWire 추정 25ms, 미보고 시 유선 25ms / Bluetooth 50ms)으로 출력 시차를 보정합니다. 앨범 아트(`Roles.ARTWORK`, JPEG/PNG/BMP 최대 1 MiB, 메모리 전용)도 수신해 `GET /v1/sendspin/speakers/{id}/artwork`로 제공합니다. FLAC/Opus 코덱과 Sendspin Source는 독립 바이너리 크기를 유지하기 위해 보류했습니다. 자연 종료 시 마지막 청크까지 보낸 뒤 출력을 닫습니다. 재생 중 44.1kHz와 48kHz 사이를 전환하면 같은 경로를 다시 확인하는 동안 소리가 잠시 끊길 수 있습니다. 실제 Music Assistant와 실물 Bluetooth 장비는 아직 미검증입니다. 동기화 실패가 반복되면 서버 연결과 스피커 출력 상태를 확인한 뒤 Music Assistant에서 재생을 다시 시작하세요.
