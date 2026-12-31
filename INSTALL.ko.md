# Bluadio Linux 설치 안내

[빠른 시작](README.ko.md)

## 한 줄 설치와 제거

64비트 ARM(arm64) 또는 Intel/AMD(amd64)의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용한다. Debian 12에서는 아무것도 바꾸지 않고 멈춘다. 오디오 세션 사용자로 SSH 접속해 붙여 넣는다. git이나 저장소 복제는 필요 없다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

- GitHub에 연결할 수 없으면 제거는 `~/.local/bin/bluadio uninstall`로 한다.
- `curl: command not found`가 나오면 `sudo apt install curl`을 먼저 실행한다.
- 필요한 패키지는 openssl, bluez, pipewire, pipewire-bin, wireplumber, libspa-0.2-bluetooth, mpv다. 빠진 것이 있으면 목록을 보여 주고 물어본 뒤 sudo로 설치한다. 거절하면 아무것도 바꾸지 않는다. 다른 패키지를 지워야 설치할 수 있는 경우에는 멈춘다.
- 오디오 패키지를 새로 설치했다면 다시 로그인하고 같은 줄을 실행한다. mpv나 openssl만 설치했다면 그대로 이어서 설치한다.
- 다른 계정이 `~/.config` 같은 폴더를 바꿀 수 있으면 물어본 뒤 그 권한만 거둔다. 폴더 소유자가 다르면 실행할 `sudo chown` 명령을 보여 준다.
- 터미널 없이 실행하면 패키지를 설치하지 않고 명령만 보여 준다. 설치한 패키지는 Bluadio를 제거해도 남는다.
- 블루투스가 소프트웨어로 차단돼 있으면 설치할 때 묻지 않고 푼다. 권한이 필요하면 sudo를 쓰며, 암호가 필요한 계정이면 암호를 묻는다. 풀지 못해도 설치는 계속하고 `sudo rfkill unblock bluetooth`를 안내한다. 기기의 물리 스위치는 직접 켜야 한다. 제거해도 다시 차단하지 않는다.
- 쓸 수 있는 어댑터가 없으면 서비스가 시작 후 한 번 켠다. 다른 어댑터를 쓰고 있으면 꺼 둔 어댑터는 건드리지 않는다. 그 뒤 직접 끄면 그대로 두고, HA에서 검색을 누르면 다시 켠다. `~/.local/bin/bluadio doctor`의 adapters에 `powered_off`가 나오면 꺼진 상태다.
- `sudo loginctl enable-linger`를 안내하면 그 명령을 한 번 실행하고 같은 줄을 다시 붙여 넣는다. polkit이 없는 최소 설치에서 나온다.
- 다운로드나 확인에 실패하면 받은 임시 파일을 지우고 끝난다. 연결을 확인하고 다시 실행한다. 파일이 다르다는 오류가 반복되면 설치하지 말고 [보안 안내](SECURITY.md)를 따른다.

- 제거 명령은 설치된 프로그램으로 제거한다. 프로그램 파일만 사라졌다면 확인을 마친 배포판을 받아 남은 기록을 정리한다. 설치한 적이 없으면 아무것도 바꾸지 않는다.

## 소스에서 설치

Linux에서 uv, binutils와 Python 빌드 환경을 준비하고 저장소 루트에서 `sh tools/build-linux.sh`를 실행한다. 결과 파일은 `dist/bluadio`다. 기본 홈 경로와 사용자 systemd를 사용하는 Debian 계열을 가정하며 OpenSSL과 MPV가 호스트에 필요하다.

오디오 세션 사용자로 다음 명령을 실행한다. sudo는 사용하지 않는다.

```sh
./dist/bluadio install
```

- 설치기는 BlueZ, PipeWire, WirePlumber, Bluetooth 오디오 플러그인, MPV, 사용자 systemd와 8787 포트를 확인한다. 설치 전에 점검만 하려면 `./dist/bluadio preflight`로 구성 요소를 확인한다. 누락된 패키지와 서비스를 준비하고 설치 명령을 다시 실행한다.
- 로그인 없이 시작하는 설정이 꺼져 있으면 한 번 동의를 요청한다. 같은 계정의 다른 사용자 서비스에도 적용되기 때문이다. 거절하면 새 설치를 시작하지 않는다.
- 설치 시 사용자 실행 링크와 자동 시작 링크를 만들고 즉시 시작한다. HTTPS는 모든 IPv4 인터페이스의 8787 포트에서 수신한다. 신뢰하는 LAN에서만 사용하고 인터넷으로 포트를 전달하지 않는다. 기본 오디오 출력, 방화벽, 기존 페어링은 변경하지 않는다.
- 터미널에 표시된 주소, 인증서 지문, 일회용 코드를 HA 등록 화면에서 사용한다. 코드는 10분간 유효하다. 만료됐으면 `~/.local/bin/bluadio enroll`로 다시 발급한다. 등록값은 이슈나 로그에 공유하지 않는다.

## 확인과 복구

`~/.local/bin/bluadio status`로 실행 상태를 확인한다. 시작되지 않으면 `systemctl --user status bluadio.service`와 `journalctl --user -u bluadio.service`를 로컬에서 확인한다. 설치 중 중단됐다면 같은 실행 파일로 설치를 다시 실행한다. 파일 충돌 시 기존 파일을 백업하고 소유권을 확인한다. 수정된 서비스 파일이나 다른 서비스의 설정을 강제로 덮어쓰지 않는다.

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

## 블루투스 진단

스피커로 재생하는 동안 `bluadio doctor`의 `a2dp_delay`를 확인하세요. `available`은 BlueZ에서 Delay 값을 관측했다는 뜻입니다. `unknown`은 지원 여부 미확인, 빈 목록은 관측된 출력 연결이 없다는 뜻입니다. `initial_ms`와 `current_ms`는 최초 관측값과 현재 보고값입니다. `null`은 값 없음이며 0과 다릅니다. `changes`에는 최근 16회 변경 시각(Unix 초), 지연(ms), 전송 상태가 남습니다. 종료된 연결은 최근 4개까지 보관하며 서비스 재시작 시 이력이 사라집니다. `bluadio monitor`에서는 새 `bluetooth.delay` 이벤트를 볼 수 있습니다. 실제 음향 지연을 측정하거나 출력을 보정하지 않습니다.

## 선택 기능: BLE 프록시

선택 기능 `ble_proxy`(API v1)는 신규·기존 설치 모두 기본 꺼짐입니다. Home Assistant의 **설정 → 기기 및 서비스 → Bluadio → 구성**에서 설정합니다.

- 어댑터별 역할: `audio_only`(기본), `ble_only`, `dual`(실험적), `disabled`.
- **스캔 모드**의 기본값은 **자동**입니다. 수동 스캔이 가능하면 평소에는 광고를 듣고 Home Assistant가 요청할 때만 잠시 활성 스캔합니다. 지원하지 않으면 활성으로 동작합니다. **활성**은 추가 정보를 요청하고 **수동 모드**는 광고만 받아 일부 정보가 누락될 수 있습니다. 수동 모드에는 BlueZ 광고 모니터 지원이 필요합니다.
- 서비스와 HA 통합을 모두 업데이트한 뒤 **모든 BLE 기기 연결 허용**을 켜면 주소 등록 없이 HA에서 GATT 연결을 요청할 수 있습니다. 끄면 광고만 받습니다. **연결 슬롯 수**는 어댑터당 1~8개이며 기본값은 1개입니다. 여러 연결은 실험적입니다. 재생이 끊기면 1개로 낮추세요. 기존 주소 제한은 업데이트만으로 해제되지 않습니다. 설정을 다시 저장할 때 전체 허용 여부를 선택하세요. 이중 모드 기기와 다른 앱 소유의 OS 페어링은 보호됩니다.
- 옵션을 끄거나 동글이 분리되거나 BLE 이벤트 연결이 15초 이상 끊기면 서비스가 시작한 BLE 검색·구독·슬롯만 정리하며 A2DP 재생과 OS 페어링은 유지합니다.
- 토큰을 폐기(`bluadio revoke` 또는 `DELETE /v1/session`)하면 관리자 세션이 종료되므로 서비스가 시작한 BLE 작업 정리와 함께 활성 오디오 재생 임대도 중지됩니다. 스피커 등록, 다른 앱의 연결과 기존 OS 페어링은 유지합니다.
- BLE 주소 원문, 광고 페이로드, GATT 값, 인증 토큰은 상태 응답, 진단, 로그에서 제외합니다.

## 업데이트와 되돌리기

재생을 정지한 뒤 실행한다. 직전 버전으로 되돌릴 때만 `~/.local/bin/bluadio rollback`을 실행한다.

배포 채널이 없어 `update_unavailable`이 표시되면 `~/.local/bin/bluadio uninstall --keep-data`로 제거하고 다시 설치한다. Home Assistant의 **재구성**에서 새 지문과 코드를 입력한다.

```sh
~/.local/bin/bluadio update --check
~/.local/bin/bluadio update
```

- 스피커를 사용 중이면 busy로 거절하고 재생을 끊지 않는다. 진행 중에는 스피커를 사용할 수 없다.
- 서명과 파일 해시를 확인한 버전만 설치한다. 새 버전이 정상 동작하지 않으면 이전 버전으로 자동 복구한다. 등록, 이름, 인증서는 유지한다.
- 전원이 끊기면 다음 시작에서 스스로 마무리하거나 되돌린다. 결과는 `~/.local/bin/bluadio status`의 버전으로 확인한다.

- restore_failed가 나오면 `~/.local/share/bluadio`와 `~/.local/state/bluadio`의 파일을 지우지 말고 `journalctl --user -u bluadio-update.service`를 확인한다.
- HA의 업데이트 엔티티에서도 설치할 수 있다. 별도 권한이나 재등록은 필요 없다.

## 제거

가능하면 HA에서 해당 프록시를 먼저 제거한다. 다음 명령으로 서비스 중지, 자동 시작 해제, 전용 프로그램과 기본 데이터 제거를 함께 수행한다.

```sh
~/.local/bin/bluadio uninstall
```

기기 ID와 검색 설정을 유지하려면 제거 명령에 `--keep-data`를 붙인다. 인증서와 등록 비밀은 제거되므로 재설치 후 다시 등록한다. 공유 패키지, OS 페어링, 다른 서비스도 사용하는 로그인 전 시작 설정은 남긴다. 제거가 끝나면 실행 링크도 사라진다. 직접 빌드한 파일이 남아 있다면 `./dist/bluadio uninstall`을 다시 실행해도 관리 대상이 없을 때는 아무 파일도 변경하지 않는다.
