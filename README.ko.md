# Bluadio

[![CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eigger/bluadio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/eigger/bluadio)](https://github.com/eigger/bluadio/releases)
[![Python](https://img.shields.io/badge/python-%3E%3D3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/github/license/eigger/bluadio)](https://github.com/eigger/bluadio/blob/main/LICENSE)
[![Self-hosted](https://img.shields.io/badge/hosting-self--hosted-2563EB)](install.sh)
[![Platform](https://img.shields.io/badge/platform-Linux%20ARM64-FCC624?logo=linux&logoColor=black)](#필요한-환경)

Linux 호스트를 통해 Home Assistant 미디어를 블루투스 스피커 또는 유선 출력으로 재생합니다.

[English](README.md) · **한국어**

Home Assistant → HTTPS와 WebSocket → Bluadio → MPV → PipeWire → 블루투스 스피커 또는 유선 출력

## 필요한 환경

- 64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다.
- 유선 출력 또는 Classic Bluetooth 어댑터와 A2DP 스피커.
- Home Assistant 2026.8.0 이상과 [Bluadio 통합](https://github.com/eigger/hass-bluadio).

## 첫 실행

root가 아닌 오디오 사용자로 SSH 접속해 한 줄을 붙여 넣습니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

설치가 끝나면 HA 등록에 쓸 주소, 지문, 코드가 나옵니다. 설치 중에 다음 작업을 할 수 있습니다.

- **패키지:** `openssl`, `bluez`, `pipewire`, `pipewire-bin`, `wireplumber`, `libspa-0.2-bluetooth`, `mpv`가 필요합니다. 빠진 패키지가 있으면 목록을 보여 주고, 동의하면 sudo로 설치합니다. 오디오 패키지를 새로 설치했다면 안내에 따라 다시 로그인해 같은 줄을 붙여 넣습니다.
- **로그인 전 시작:** 한 번 물어봅니다. 동의하면 같은 계정의 다른 사용자 서비스에도 적용됩니다.
- **블루투스:** 차단돼 있으면 스크립트가 묻지 않고 풀며, 필요하면 sudo를 사용합니다. 서비스는 시작할 때와 스피커를 검색할 때 어댑터를 켭니다. 다른 어댑터가 켜져 있으면 꺼 둔 어댑터는 그대로 둡니다.

사용자 서비스와 자동 시작 링크, CLI를 만듭니다. 방화벽, 기본 출력, 기존 페어링은 유지됩니다. 서비스는 모든 IPv4 인터페이스의 TCP 8787 포트에서 수신합니다. 신뢰하는 LAN에서만 사용하고 인터넷에 개방하지 마세요.

터미널 없이 실행하면 패키지를 설치할 명령만 보여 줍니다. 로그인 전 시작을 미리 승인하려면 `| sh -s -- install --enable-linger`를 사용합니다.

### 버전과 서명

주소는 버전이 바뀌어도 같습니다. 최신 정식판에 첨부된 `install.sh`를 실행하고, 정식판이 없는 동안에는 최신 베타를 사용합니다. 특정 버전을 설치하려면 해당 릴리스에 첨부된 `install.sh` 주소를 사용합니다.

정식판은 서명합니다. 설치 스크립트에 프로젝트 공개키가 들어 있어 다른 키로 서명한 파일은 거절합니다. 베타는 서명하지 않으며 스크립트에 적힌 체크섬과 같은 파일만 설치합니다. 어느 쪽이든 스크립트 자체를 신뢰하는 근거는 GitHub 주소입니다. 코드를 먼저 읽으려면 주소를 브라우저에서 엽니다.

### 직접 빌드

신뢰하는 소스에서 uv와 binutils, 위에 적은 패키지를 준비하고 저장소 루트에서 실행합니다.

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

`preflight`가 알린 문제를 해결한 뒤 `./dist/bluadio install`을 실행합니다.

## Home Assistant 연결

1. [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration)로 통합을 설치하고 HA를 다시 시작합니다. 자세한 방법은 [통합 설치 안내](https://github.com/eigger/hass-bluadio#installation)에 있습니다.
2. HA 내부 URL을 설정합니다.
3. 설정 → 기기 및 서비스에서 Bluadio를 추가합니다. 호스트 주소, 로컬 터미널에 표시된 SHA-256 지문과 등록 코드를 입력합니다.
4. 사용할 스피커만 승인합니다.

코드는 10분 후 만료됩니다. `~/.local/bin/bluadio enroll`로 재발급합니다. 지문이 바뀌면 등록을 멈추고 호스트에서 직접 확인합니다. 기존 접근 권한을 폐기하려면 `~/.local/bin/bluadio revoke`를 실행하고 다시 등록합니다.

## Home Assistant에서 재생

**유선 출력**은 서비스와 통합을 모두 지원 버전으로 업데이트한 뒤 Bluadio → **스피커 추가**에서 USB DAC, AUX 또는 HDMI를 선택하고 **생성**을 누르세요. 출력마다 독립적인 미디어 플레이어가 생깁니다. 스피커 등록을 삭제해도 호스트 오디오 설정은 유지됩니다.

프록시에서 서비스 사용자로 `wpctl status`를 실행해 Audio → Sinks에 원하는 출력이 있는지 확인하세요. PipeWire가 별도 출력으로 제공하는 활성 프로필만 표시됩니다. 같은 출력의 여러 잭은 구분하지 못하며 AUX 케이블을 빼도 출력이 남을 수 있습니다. USB DAC는 같은 포트에 다시 꽂으면 출력 식별자가 유지되는 한 기존 플레이어가 복구됩니다. 재생은 직접 다시 시작하세요. 유선 출력은 모의 환경에서 검증했습니다.

아래 기능을 쓰려면 서비스와 통합을 모두 최신 버전으로 업데이트합니다.

- **대기열:** 목록과 반복·셔플은 HA가 관리합니다. 곡이 정상적으로 끝나면 프록시가 다음 곡을 기다리며 최대 15초 동안 출력을 유지합니다.
- **음성 안내:** 음악을 일시정지하고 같은 출력에서 최대 120초 재생합니다. 음량·음소거·일시정지·재개로 안내를 중단할 수 있습니다. 정지하거나 새 곡을 선택하면 원래 음악은 재개하지 않습니다.
- **재생 위치:** 프록시가 보관한 구간 안에서 이동할 수 있습니다. 이동이 거절돼도 재생은 계속됩니다. 긴 파일은 MPV가 출력마다 앞뒤로 최대 32MiB씩 보관하며, 프로세스 자체에도 메모리가 필요합니다.
- **음향 모드:** Flat(기본), Voice, Bass입니다. 재생 문제가 있으면 Flat을 선택하고 정지한 뒤 HA 파일의 접근 권한을 확인하세요.

### 출력 음질

Home Assistant의 스피커 기기 페이지 **구성**에서 **Bluetooth 코덱 선호 설정** 또는 **유선 샘플레이트 및 PCM 형식**을 고르세요. hass-bluadio 0.8.0부터 해당하며, 0.7.0에서는 **스피커 설정 변경**에 있습니다. 선택한 값은 다음 재생부터 적용됩니다. 프록시와 통합을 모두 업데이트하세요. 구형 프록시는 기존 방식으로 재생합니다.

- Bluetooth에서는 **음질 우선**으로 PipeWire의 음질 우선 또는 기본 A2DP 프로필을 요청하거나 코덱을 직접 선택합니다. 지원하지 않는 선택은 현재 프로필을 유지합니다. **자동**은 프로필을 변경하지 않습니다. 선택한 프로필은 같은 장치를 쓰는 다른 앱에도 영향을 줄 수 있습니다.
- USB DAC, AUX, HDMI에서는 MPV 출력 샘플레이트를 선택합니다. 원본과 다르면 변환이 발생하므로 기본값인 **자동**을 권장합니다. 높은 수치가 음질 향상을 보장하지 않습니다.

연결된 출력이 PipeWire에 보고한 항목만 선택할 수 있습니다. 유선에서는 샘플레이트만 지정하거나 같은 조건에서 지원하는 16·24·32비트 정수 또는 32비트 부동소수점 PCM 형식을 함께 지정할 수 있습니다. 자동만 보이면 해당 출력으로 재생을 시작한 뒤 잠시 기다리세요. 저장한 값은 항상 유지됩니다.

**24비트 유선 출력**에서 3 B는 샘플당 3바이트(`S24LE`), 4 B는 4바이트에 유효 24비트를 담는 형식(`S24_32LE`)입니다. 둘 다 24비트입니다. MPV에서 32비트 정수로 전달하고 선택한 ALSA 출력에 24비트 형식을 임시 요청합니다. 장치가 32비트만 보고하면 24비트는 표시되지 않습니다.

다른 앱과 출력을 공유할 수 있으므로 형식 변경은 연결된 스트림이 없는 절전 상태에서만 시도합니다. `output_busy`이면 다른 재생을 정지하고 몇 초 후 다시 재생하세요. `format_failed`이면 자동을 선택하세요. 재생 시작 후 임시 설정을 복원합니다. 복원 실패가 표시되거나 시작 중 서비스가 강제 종료돼 형식이 고정됐다면 다른 재생도 정지한 뒤 해당 장치를 다시 연결하거나 PipeWire를 재시작하세요.

**출력 설정 일치 여부** 센서는 현재 곡의 요청과 관측값을 비교합니다. 예를 들어 96kHz를 요청했는데 48kHz가 관측되면 **불일치**입니다. 자동과 음질 우선은 특정 값이 정해지지 않아 별도로 표시합니다. 속성의 `configured`는 저장값, `requested`는 현재 곡의 요청값이며 `configured_comparison`과 `comparison`은 각각의 비교 결과입니다. 재생 중 변경한 설정은 다음 곡부터 적용됩니다. `fallback`이 `not_advertised`이면 재생 경로가 해당 조합을 보고하지 않았고, `profile_failed`이면 Bluetooth 프로필 변경 명령이 실패했습니다. 이때 같은 장치에서 기존 설정으로 재생을 시도합니다.

재생 중 기기 진단 센서에서 Bluetooth 코덱이나 유선 샘플레이트를 확인하세요. 속성에는 PipeWire 출력 노드가 보고한 샘플레이트(Hz), 채널 수, PCM 형식이 표시됩니다. 전송 비트레이트는 측정하지 않습니다. 정지하거나 정보가 없으면 알 수 없음으로 표시됩니다. 재생이 실패하면 자동으로 되돌리고 연결을 끊은 뒤 다시 재생하세요.

## Home Assistant 없이 스피커 확인

스피커를 페어링 모드로 두고 설치한 기기에서 실행합니다. 이름이나 이름 앞에 표시되는 다섯 글자를 입력합니다.

| 명령 | 용도 |
|---|---|
| `~/.local/bin/bluadio scan` | 스피커 검색 |
| `~/.local/bin/bluadio pair "이름"` | 페어링 |
| `~/.local/bin/bluadio test "이름"` | 연결해서 시험음을 재생하고 연결 해제 |
| `~/.local/bin/bluadio play "이름" music.mp3` | 파일이나 URL 재생. `p` 일시정지, `+`와 `-` 음량, `m` 음소거, `q` 정지 |
| `~/.local/bin/bluadio connect "이름"` | Ctrl+C를 누를 때까지 연결 유지 |
| `~/.local/bin/bluadio speakers` | 페어링한 스피커 목록 |
| `~/.local/bin/bluadio stop` | 모든 터미널에서 실행한 위 명령 정지 |
| `~/.local/bin/bluadio remove "이름"` | 페어링 삭제 |
| `~/.local/bin/bluadio logs -f` | 로그를 계속 보기. `--bluetooth`를 붙이면 시스템 Bluetooth 로그도 표시 |
| `~/.local/bin/bluadio monitor` | Bluetooth와 스피커 상태 변화를 실시간으로 보기 |
| `~/.local/bin/bluadio history` | 최근 Home Assistant 요청과 오류 |
| `~/.local/bin/bluadio debug` | 공유용 진단 보고서. 스피커 이름과 주소 대부분을 숨깁니다 |

스피커로 재생하는 동안 `bluadio doctor`의 `a2dp_delay`를 확인하세요. `available`은 BlueZ에서 Delay 값을 관측했다는 뜻입니다. `unknown`은 지원 여부 미확인, 빈 목록은 관측된 출력 연결이 없다는 뜻입니다. `initial_ms`와 `current_ms`는 최초 관측값과 현재 보고값입니다. `null`은 값 없음이며 0과 다릅니다. `changes`에는 최근 16회 변경 시각(Unix 초), 지연(ms), 전송 상태가 남습니다. 종료된 연결은 최근 4개까지 보관하며 서비스 재시작 시 이력이 사라집니다. `bluadio monitor`에서는 새 `bluetooth.delay` 이벤트를 볼 수 있습니다. 실제 음향 지연을 측정하거나 출력을 보정하지 않습니다.

HA에서도 확인하려면 hass-bluadio와 서비스를 함께 업데이트하세요. 스피커 기기의 **진단**에 현재 연결의 지연 보고 지원 여부와 보고값(ms)이 표시됩니다.

터미널을 닫으면 재생이 끝납니다. Home Assistant가 어댑터를 쓰는 동안 이 명령은 `busy`를 표시하고, 반대도 같습니다. Home Assistant에서 쓰려면 거기서도 스피커를 승인합니다. `/tmp`에 있는 파일은 재생할 수 없습니다.

## 복구와 제거

### 문제 해결

- `~/.local/bin/bluadio status`와 `~/.local/bin/bluadio doctor`로 진단합니다. 시작 실패 시 `~/.local/bin/bluadio logs`를 확인합니다.
- 설치가 중단됐다면 같은 줄이나 같은 실행 파일로 다시 설치합니다.
- 재생이 끊기면 스피커 전원과 선택 경로, PipeWire 상태를 확인합니다. 기본 출력으로 자동 전환하지 않습니다.

### 정식판 업데이트

먼저 재생을 멈춥니다. HA의 업데이트 엔티티에서 설치하거나 호스트에서 실행합니다.

```sh
~/.local/bin/bluadio update --check
~/.local/bin/bluadio update
```

직전 설치 버전으로 돌아가려면 `~/.local/bin/bluadio rollback`을 사용합니다. 복구 실패 시 데이터와 상태 폴더를 보존합니다.

### 베타와 개발 빌드의 버전 변경

이 빌드는 스스로 업데이트하지 못합니다.

1. HA에서 `media_player.media_stop` 액션으로 재생을 멈추고 스피커가 대기 상태가 될 때까지 기다립니다.
2. `~/.local/bin/bluadio uninstall --keep-data`를 실행하고 새 버전을 설치합니다.
3. HA의 Bluadio → 구성 → 프록시 재인증 또는 제거에서 제거를 선택하지 않고 해당 프록시를 고릅니다.
4. 기기 및 서비스의 재인증 카드에 새 지문과 코드를 입력합니다. 통합을 새로 추가하지 마세요.

### 제거

HA에서 항목을 먼저 지우고 붙여 넣습니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

`~/.local/bin/bluadio uninstall`도 같은 작업을 합니다. 기기 ID와 검색 설정을 유지하려면 어느 쪽이든 `--keep-data`를 붙입니다. 인증 정보는 삭제되고 공유 패키지, 페어링, 로그인 전 시작 설정은 남습니다.

[상세 설치 안내](INSTALL.ko.md) · [개발과 테스트](CONTRIBUTING.md) · [보안](SECURITY.md) · [변경 내역](CHANGELOG.md) · [제3자 소프트웨어](THIRD_PARTY.md) · [MIT 라이선스](LICENSE)
