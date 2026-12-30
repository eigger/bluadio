# Bluadio

Linux 호스트를 통해 Home Assistant 미디어를 블루투스 스피커로 재생합니다.

[English](README.md) · **한국어** · [CI](https://github.com/eigger/bluadio/actions/workflows/ci.yml) · [릴리스](https://github.com/eigger/bluadio/releases)

Home Assistant → HTTPS와 WebSocket → Bluadio → MPV → PipeWire → 블루투스 스피커

**베타이며 실제 기기에서 검증하지 않았습니다.** Debian 13 ARM64 컨테이너와 가상 스피커로 시험했습니다. Debian 12에서는 서비스 시작과 등록 코드 발급만 확인했습니다. Raspberry Pi 부팅, 실제 블루투스 출력과 두 어댑터 동시 사용은 검증 전입니다.

## 첫 실행

64비트 ARM Debian 계열 Linux가 필요합니다. 오디오 사용자로 로그인해 사용자 systemd, BlueZ, PipeWire, WirePlumber, libspa-0.2-bluetooth, OpenSSL, MPV를 준비합니다. [릴리스](https://github.com/eigger/bluadio/releases)에 베타가 올라오면 압축 파일과 `SHA256SUMS`를 빈 폴더에 내려받아 그 폴더에서 sudo 없이 실행합니다.

```sh
sha256sum -c SHA256SUMS
tar -xzf bluadio-0.1.0b1-linux-arm64.tar.gz
./bluadio preflight
./bluadio install
```

베타는 서명하지 않습니다. 체크섬은 다운로드 손상만 확인하며 배포자를 증명하지 않습니다. 신뢰하는 소스에서 직접 빌드하려면 uv와 binutils를 준비하고 저장소 루트에서 실행합니다.

```sh
sh tools/build-linux.sh
./dist/bluadio --version
./dist/bluadio preflight
```

`preflight`가 알린 문제를 해결한 뒤 설치합니다. 직접 빌드했다면 `./dist/bluadio install`을 사용합니다. 사용자 서비스와 자동 시작 링크, CLI를 만들고 모든 IPv4 인터페이스의 TCP 8787 포트에서 수신합니다. 신뢰하는 LAN에서만 사용하고 인터넷에 개방하지 마세요. 로그인 전 시작에 동의하면 같은 계정의 다른 사용자 서비스에도 적용됩니다. 방화벽, 기본 출력, 기존 페어링은 유지됩니다.

## Home Assistant 연결

개발판은 [통합 설치 안내](https://github.com/eigger/hass-bluadio/tree/main)를 따릅니다. [HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=eigger&repository=hass-bluadio&category=integration)는 정식 출시 후 사용합니다. HA 내부 URL을 설정하고 설정 → 기기 및 서비스에서 Bluadio를 추가합니다. 호스트 주소, 로컬 터미널에 표시된 SHA-256 지문과 등록 코드를 입력합니다. 사용할 스피커만 승인합니다.

코드는 10분 후 만료됩니다. `~/.local/bin/bluadio enroll`로 재발급합니다. 지문이 바뀌면 등록을 멈추고 호스트에서 직접 확인합니다. 기존 접근 권한을 폐기하려면 `~/.local/bin/bluadio revoke`를 실행하고 다시 등록합니다.

## 복구와 제거

- `~/.local/bin/bluadio status`와 `~/.local/bin/bluadio doctor`로 진단합니다. 시작 실패 시 `journalctl --user -u bluadio.service`를 로컬에서 확인합니다. 설치가 중단됐다면 같은 실행 파일로 다시 설치합니다.
- 재생이 끊기면 스피커 전원과 선택 경로, PipeWire 상태를 확인합니다. 기본 출력으로 자동 전환하지 않습니다.
- 베타는 자동 업데이트를 지원하지 않습니다. 버전을 바꾸는 방법: HA에서 `media_player.media_stop` 액션으로 재생을 멈추고 스피커가 대기 상태가 될 때까지 기다립니다. `~/.local/bin/bluadio uninstall --keep-data`를 실행하고 새 파일을 설치합니다. HA의 Bluadio → 구성 → 프록시 재인증 또는 제거에서 제거를 선택하지 않고 해당 프록시를 고른 뒤, 기기 및 서비스의 재인증 카드에 새 지문과 코드를 입력합니다. 통합을 새로 추가하지 마세요. 서명 배포가 시작되면 재생을 멈추고 `~/.local/bin/bluadio update --check`로 확인한 뒤 `~/.local/bin/bluadio update`를 실행합니다. 직전 설치 버전으로 돌아가려면 `~/.local/bin/bluadio rollback`을 사용합니다. 복구 실패 시 데이터와 상태 폴더를 보존합니다.
- HA 항목을 제거한 뒤 `~/.local/bin/bluadio uninstall`을 실행합니다. 기기 ID와 검색 설정을 유지하려면 `--keep-data`를 추가합니다. 인증 정보는 삭제되고 공유 패키지, 페어링, 로그인 전 시작 설정은 남습니다.

[상세 설치 안내](INSTALL.ko.md) · [개발과 테스트](CONTRIBUTING.md) · [보안](SECURITY.md) · [변경 내역](CHANGELOG.md) · [제3자 소프트웨어](THIRD_PARTY.md) · [MIT 라이선스](LICENSE)
