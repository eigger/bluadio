# Bluadio

Linux 호스트를 통해 Home Assistant 미디어를 블루투스 스피커로 재생합니다.

[English](README.md) · **한국어** · [CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml) · [릴리스](https://github.com/eigger/bluadio/releases)

Home Assistant → HTTPS와 WebSocket → Bluadio → MPV → PipeWire → 블루투스 스피커

**실제 기기에서 검증하지 않았습니다.** Debian 13 ARM64 컨테이너와 가상 스피커로 시험했습니다. Debian 12에서는 서비스 시작과 등록 코드 발급만 확인했습니다. Raspberry Pi 부팅, 실제 블루투스 출력과 두 어댑터 동시 사용은 검증 전입니다.

## 첫 실행

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상이 필요합니다. Debian 12(bookworm)에서는 아무것도 바꾸지 않고 설치를 멈춥니다. root가 아닌 오디오 사용자로 SSH 접속해 한 줄을 붙여 넣습니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

`openssl`, `bluez`, `pipewire`, `pipewire-bin`, `wireplumber`, `libspa-0.2-bluetooth`, `mpv`가 필요합니다. 빠진 패키지가 있으면 목록을 보여 주고, 동의하면 sudo로 설치합니다. 오디오 패키지를 새로 설치했다면 안내에 따라 다시 로그인해 같은 줄을 붙여 넣습니다. 터미널 없이 실행하면 설치할 명령만 보여 줍니다. 이 패키지는 Bluadio를 제거해도 남습니다. 블루투스가 차단돼 있으면 스크립트가 묻지 않고 풀며, 필요하면 sudo를 사용합니다. 서비스는 시작할 때와 스피커를 검색할 때 어댑터를 켭니다. 다른 어댑터가 켜져 있으면 꺼 둔 어댑터는 그대로 둡니다. 로그인 전 시작은 한 번 물어봅니다. 설치가 끝나면 HA 등록에 쓸 주소, 지문, 코드가 나옵니다.

제거하려면 HA에서 항목을 먼저 지우고 붙여 넣습니다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

기기 ID와 검색 설정을 유지하려면 `--keep-data`를 붙입니다. 터미널 없이 설치할 때는 `| sh -s -- install --enable-linger`를 사용합니다. 이 옵션은 같은 계정의 모든 사용자 서비스가 로그인 전에 시작하도록 승인합니다.

주소는 버전이 바뀌어도 같습니다. 최신 정식판을 사용하고, 정식판이 없는 동안에는 최신 베타를 사용합니다. 특정 버전을 설치하려면 해당 릴리스에 첨부된 `install.sh` 주소를 사용합니다.

정식판은 서명합니다. 설치 스크립트에 프로젝트 공개키가 들어 있어 다른 키로 서명한 파일은 거절합니다. 베타는 서명하지 않으며 스크립트에 적힌 체크섬과 같은 파일만 설치합니다. 어느 쪽이든 스크립트 자체를 신뢰하는 근거는 GitHub 주소입니다. 코드를 먼저 읽으려면 주소를 브라우저에서 엽니다. 이 스크립트는 릴리스에 첨부된 `install.sh`를 실행합니다.

신뢰하는 소스에서 직접 빌드하려면 uv와 binutils, 스크립트가 안내하는 패키지를 준비하고 저장소 루트에서 실행합니다.

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

`preflight`가 알린 문제를 해결한 뒤 `./dist/bluadio install`을 실행합니다. 사용자 서비스와 자동 시작 링크, CLI를 만들고 모든 IPv4 인터페이스의 TCP 8787 포트에서 수신합니다. 신뢰하는 LAN에서만 사용하고 인터넷에 개방하지 마세요. 로그인 전 시작에 동의하면 같은 계정의 다른 사용자 서비스에도 적용됩니다. 방화벽, 기본 출력, 기존 페어링은 유지됩니다.

## Home Assistant 연결

[HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration)로 통합을 설치하고 HA를 다시 시작합니다. HA 2026.8.0 이상이 필요합니다. 자세한 방법은 [통합 설치 안내](https://github.com/eigger/hass-bluadio#installation)에 있습니다. HA 내부 URL을 설정하고 설정 → 기기 및 서비스에서 Bluadio를 추가합니다. 호스트 주소, 로컬 터미널에 표시된 SHA-256 지문과 등록 코드를 입력합니다. 사용할 스피커만 승인합니다.

코드는 10분 후 만료됩니다. `~/.local/bin/bluadio enroll`로 재발급합니다. 지문이 바뀌면 등록을 멈추고 호스트에서 직접 확인합니다. 기존 접근 권한을 폐기하려면 `~/.local/bin/bluadio revoke`를 실행하고 다시 등록합니다.

서비스 업데이트는 HA의 업데이트 엔티티에서 설치할 수 있습니다. 먼저 재생을 멈추세요.

HA에서 재생 위치를 바꿀 때는 프록시가 보관한 구간 안에서만 이동할 수 있습니다. 이동이 거절돼도 재생은 계속됩니다. 긴 파일은 MPV가 출력마다 앞뒤로 최대 32MiB씩 보관하며, 프로세스 자체에도 메모리가 필요합니다.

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

터미널을 닫으면 재생이 끝납니다. Home Assistant가 어댑터를 쓰는 동안 이 명령은 `busy`를 표시하고, 반대도 같습니다. Home Assistant에서 쓰려면 거기서도 스피커를 승인합니다. `/tmp`에 있는 파일은 재생할 수 없습니다.

## 복구와 제거

- `~/.local/bin/bluadio status`와 `~/.local/bin/bluadio doctor`로 진단합니다. 시작 실패 시 `~/.local/bin/bluadio logs`를 확인합니다. 설치가 중단됐다면 같은 실행 파일로 다시 설치합니다.
- 재생이 끊기면 스피커 전원과 선택 경로, PipeWire 상태를 확인합니다. 기본 출력으로 자동 전환하지 않습니다.
- 정식판을 업데이트하려면 재생을 멈추고 `~/.local/bin/bluadio update --check`로 확인한 뒤 `~/.local/bin/bluadio update`를 실행합니다. 직전 설치 버전으로 돌아가려면 `~/.local/bin/bluadio rollback`을 사용합니다. 복구 실패 시 데이터와 상태 폴더를 보존합니다.
- 베타와 개발 빌드는 스스로 업데이트하지 못합니다. 버전을 바꾸는 방법: HA에서 `media_player.media_stop` 액션으로 재생을 멈추고 스피커가 대기 상태가 될 때까지 기다립니다. `~/.local/bin/bluadio uninstall --keep-data`를 실행하고 새 파일을 설치합니다. HA의 Bluadio → 구성 → 프록시 재인증 또는 제거에서 제거를 선택하지 않고 해당 프록시를 고른 뒤, 기기 및 서비스의 재인증 카드에 새 지문과 코드를 입력합니다. 통합을 새로 추가하지 마세요.
- HA 항목을 제거한 뒤 위의 한 줄 제거 명령이나 `~/.local/bin/bluadio uninstall`을 실행합니다. 기기 ID와 검색 설정을 유지하려면 `--keep-data`를 추가합니다. 인증 정보는 삭제되고 공유 패키지, 페어링, 로그인 전 시작 설정은 남습니다.

[상세 설치 안내](INSTALL.ko.md) · [개발과 테스트](CONTRIBUTING.md) · [보안](SECURITY.md) · [변경 내역](CHANGELOG.md) · [제3자 소프트웨어](THIRD_PARTY.md) · [MIT 라이선스](LICENSE)

## HA 재생 확장

통합과 프록시를 함께 업데이트하면 정상 종료 시 같은 출력에서 다음 곡을 재생할 수 있습니다. 목록과 반복·셔플은 HA가 관리합니다. 다음 명령이 없으면 최대 15초 후 점유를 해제합니다. 음성 안내는 원곡을 일시정지하고 같은 출력에서 최대 120초 재생합니다. 음량·음소거·일시정지·재개로 안내를 중단할 수 있습니다. 정지하거나 새 곡을 선택하면 원곡은 재개하지 않습니다. 음향 모드는 Flat(기본), Voice, Bass입니다. 재생 문제가 있으면 Flat을 선택하고 정지 후 HA 파일의 접근 권한을 확인하세요.
