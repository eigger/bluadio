# Bluadio Linux 설치 시험

정식판, 베타와 개발 빌드의 설치, 업데이트, 제거 절차다. ARM64 컨테이너와 가상 스피커로 시험했으며 실제 Bluetooth 스피커와 Raspberry Pi에서는 아직 확인하지 않았다. 압축 파일을 직접 내려받았다면 아래 직접 빌드 절차에서 `./dist/bluadio` 대신 압축을 푼 폴더의 `./bluadio`를 사용한다.

## 한 줄 설치와 제거

64비트 ARM의 Debian 13, Raspberry Pi OS 13(trixie), Ubuntu 24.04 이상에서 사용한다. Debian 12에서는 아무것도 바꾸지 않고 멈춘다. 오디오 세션 사용자로 SSH 접속해 붙여 넣는다. git이나 저장소 복제는 필요 없다.

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh
```

```sh
curl -fsSL https://raw.githubusercontent.com/eigger/bluadio/main/install.sh | sh -s -- uninstall
```

- 주소는 모든 버전에서 같다. main의 작은 스크립트가 최신 정식판을, 정식판이 없으면 최신 베타를 찾아 그 릴리스에 첨부된 설치 스크립트를 실행한다.
- GitHub에 연결할 수 없으면 제거는 `~/.local/bin/bluadio uninstall`로 한다.
- `curl: command not found`가 나오면 `sudo apt install curl`을 먼저 실행한다.
- 필요한 패키지는 openssl, bluez, pipewire, pipewire-bin, wireplumber, libspa-0.2-bluetooth, mpv다. 빠진 것이 있으면 목록을 보여 주고 물어본 뒤 sudo로 설치한다. 거절하면 아무것도 바꾸지 않는다. 다른 패키지를 지워야 설치할 수 있는 경우에는 멈춘다.
- 오디오 패키지를 새로 설치했다면 다시 로그인하고 같은 줄을 실행한다. mpv나 openssl만 설치했다면 그대로 이어서 설치한다.
- 다른 계정이 `~/.config` 같은 폴더를 바꿀 수 있으면 물어본 뒤 그 권한만 거둔다. 폴더 소유자가 다르면 실행할 `sudo chown` 명령을 보여 준다. 0.1.0에서 `Unsafe path`가 나오면 그 폴더에 `chmod go-w`를 실행한다.
- 터미널 없이 실행하면 패키지를 설치하지 않고 명령만 보여 준다. 설치한 패키지는 Bluadio를 제거해도 남는다.
- 블루투스가 소프트웨어로 차단돼 있으면 설치할 때 묻지 않고 푼다. 권한이 필요하면 sudo를 쓰며, 암호가 필요한 계정이면 암호를 묻는다. 풀지 못해도 설치는 계속하고 `sudo rfkill unblock bluetooth`를 안내한다. 기기의 물리 스위치는 직접 켜야 한다. 제거해도 다시 차단하지 않는다.
- 쓸 수 있는 어댑터가 없으면 서비스가 시작 후 한 번 켠다. 다른 어댑터를 쓰고 있으면 꺼 둔 어댑터는 건드리지 않는다. 그 뒤 직접 끄면 그대로 두고, HA에서 검색을 누르면 다시 켠다. `~/.local/bin/bluadio doctor`의 adapters에 `powered_off`가 나오면 꺼진 상태다.
- `sudo loginctl enable-linger`를 안내하면 그 명령을 한 번 실행하고 같은 줄을 다시 붙여 넣는다. polkit이 없는 최소 설치에서 나온다.
- 다운로드나 확인에 실패하면 받은 임시 파일을 지우고 끝난다. 연결을 확인하고 다시 실행한다. 파일이 다르다는 오류가 반복되면 설치하지 말고 [보안 안내](SECURITY.md)를 따른다.
- 같은 버전을 다시 설치하면 등록과 설정을 유지한다. 다른 버전이 설치돼 있으면 바꾸지 않고 멈춘다. [README의 복구와 제거](README.ko.md#복구와-제거)에 있는 버전 변경 절차를 따른다.
- 제거 명령은 설치된 프로그램으로 제거한다. 프로그램 파일만 사라졌다면 확인을 마친 배포판을 받아 남은 기록을 정리한다. 설치한 적이 없으면 아무것도 바꾸지 않는다.
- 정식판 스크립트는 안에 든 공개키로 서명을 확인한다. 베타 스크립트는 안에 적힌 체크섬과 같은 파일만 설치한다. 어느 쪽이든 스크립트 자체의 출처는 GitHub HTTPS 주소에 의존한다.

## 직접 빌드해 설치

Linux에서 uv와 Python 빌드 환경을 준비하고 저장소 루트에서 `sh tools/build-linux.sh`를 실행한다. 시험 파일은 `dist/bluadio`다. 현재 시험판은 기본 홈 경로와 사용자 systemd를 사용하는 Debian 계열을 가정하며 OpenSSL과 MPV가 호스트에 필요하다.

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

## 업데이트와 되돌리기

개발 빌드와 서명 없는 베타에는 배포 주소와 공개키가 없다. 아래 업데이트 명령은 update_unavailable로 끝나며 아무것도 바꾸지 않는다. 설치기는 다른 버전 위에 덮어 설치하지 않는다. 버전을 바꾸는 절차는 [README의 복구와 제거](README.ko.md#복구와-제거)를 따른다.

정식판에서는 다음 명령을 사용한다.

```sh
~/.local/bin/bluadio update --check
~/.local/bin/bluadio update
~/.local/bin/bluadio rollback
```

- 재생을 멈춘 뒤 실행한다. 스피커를 사용 중이면 busy로 거절하고 재생을 끊지 않는다. 진행 중에는 스피커를 사용할 수 없다.
- 서명과 파일 해시를 확인한 버전만 설치한다. 새 버전이 정상 동작하지 않으면 이전 버전으로 자동 복구한다. 등록, 이름, 인증서는 유지한다.
- 전원이 끊기면 다음 시작에서 스스로 마무리하거나 되돌린다. 결과는 `~/.local/bin/bluadio status`의 버전으로 확인한다.
- rollback은 직전 버전으로만 돌아간다. 한 번 되돌린 뒤 다시 실행하면 rollback_unavailable이 나온다.
- restore_failed가 나오면 `~/.local/share/bluadio`와 `~/.local/state/bluadio`의 파일을 지우지 말고 `journalctl --user -u bluadio-update.service`를 확인한다.
- HA에서도 업데이트하려면 `~/.local/bin/bluadio enroll --allow-update`로 만든 코드로 등록한다. 이미 등록했으면 재생을 멈추고 HA 통합의 **재구성**에서 지문과 새 코드를 입력한다. 스피커는 유지된다. 옵션 없이 다시 등록하면 이 권한은 사라진다.

## 제거

가능하면 HA에서 해당 프록시를 먼저 제거한다. 다음 명령으로 서비스 중지, 자동 시작 해제, 전용 프로그램과 기본 데이터 제거를 함께 수행한다.

```sh
~/.local/bin/bluadio uninstall
```

기기 ID와 검색 설정을 유지하려면 제거 명령에 `--keep-data`를 붙인다. 인증서와 등록 비밀은 제거되므로 재설치 후 다시 등록한다. 공유 패키지, OS 페어링, 다른 서비스도 사용하는 로그인 전 시작 설정은 남긴다. 제거가 끝나면 실행 링크도 사라진다. 원래 시험 파일이 있다면 `./dist/bluadio uninstall`을 다시 실행해도 관리 대상이 없을 때는 아무 파일도 변경하지 않는다.
