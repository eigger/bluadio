# Bluadio 서비스 작업 지시서

상대 작업표는 [hass-bluadio/TASKS.md](../hass-bluadio/TASKS.md)다. 첫 출시는 독립 SBC 설치를 대상으로 한다. HA 앱 패키지는 후속 단계다.

[공통 원칙](AGENTS.md) · [설계와 인수 기준](DESIGN.md)

아래 번호 순으로 진행한다. S는 독립 서비스, H는 HA 통합이다. 체크는 작업을 수행하고 완료 근거를 기록한 후에만 한다. 독립 실행 가능한 다음 작업은 계속 진행하되, 선행 조건이 충족되지 않은 단계의 성공을 가정하지 않는다.

## 개발 단계별 작업 기준

- 개발 중에는 현재 서비스와 통합으로 공동 검증한다. 과거 시험 기록은 보존하되 개발 버전별 조합 시험과 마이그레이션을 신규 작업의 완료 조건으로 두지 않는다. 설정 보존과 장애 복구는 계속 검증한다.
- 검토 중 권장 방안이 있으면 이유와 사용자 영향, 지금 적용할지 정식 출시 이후로 미룰지 제시한다.
- [ ] 첫 정식 릴리스에서 양쪽 API와 저장 형식의 기준을 기록하고 이후 지원 버전 간 호환성, 마이그레이션과 복원 시험 관리를 시작한다.

### 작업 모델과 리뷰 시점

[모델 선택 원칙](AGENTS.md)에 따라 기본 구현은 Sonnet 또는 Tera급 모델 하나가 맡는다. 독립 리뷰에는 Sol, Astra, Opus 등 가용한 모델 중 하나 또는 별도 담당자를 선정한다.

1. 작업 시작 시 단계 번호와 완료 조건, 관련 설계 절을 확인한다. 변경 중에는 영향받는 테스트부터 실행하고 병합·출시 전에는 해당 단계의 전체 검사를 수행한다.
2. 아래 대상은 관련 변경을 묶어 테스트 결과가 나온 뒤 병합 전에 독립 리뷰한다. 설계·동작이 같은 변경을 단계마다 재검토하지 않는다. 문구·배지·실행 동작에 영향 없는 생성 결과는 자체 검토한다.
3. 검토자에게 대상 SHA와 diff, 지켜야 할 조건, 관련 시험 결과와 미확인 질문만 전달한다. 검토자는 읽기 전용으로 파일·위치, 영향, 재현 조건과 누락된 시험을 짧게 보고한다. 근거가 부족할 때만 관련 범위를 넓힌다.
4. 구현자는 지적을 재현하고 수정하거나 채택하지 않은 이유를 기록한다. 수정 후 영향 검사를 다시 실행한다. 소유권·보안·호환성 등 핵심 동작이 바뀌면 변경분만 재검토한다. 필수 리뷰를 받을 수 없으면 해당 항목을 미검증으로 유지한다.

**독립 리뷰 대상** — S2~S4에서 인증·권한, 설치와 제거의 파일 변경 범위, 임대 경합과 중복 재생, 출력 격리, 서명 검증과 롤백을 바꾸는 경우가 해당한다. S6에서 배포 권한이나 서명 경로를 변경할 때도 적용한다. S8에서 최종 후보 SHA가 기존 리뷰 범위에 포함되는지 확인한다.

기록 형식 — 단계 / 대상 SHA / 구현 모델 / 자체 또는 독립 리뷰와 선택 이유 / 검토자·모델 / 발견 사항과 조치 / 재시험 결과·링크 / 남은 위험. 같은 근거는 한 번만 기록하고 다른 단계에서 참조한다.

### 새 세션으로 이어가기

- 전환 전에 현재 작업표의 해당 단계 아래에 인수인계를 한 번 갱신한다. 형식은 **단계와 목표 / 기준 SHA와 미커밋 파일 / 결정과 이유 / 통과·실패·미실행 검사 및 근거 / 남은 위험 / 다음 한 가지 작업**이다. 커밋 전이면 SHA 대신 작업 폴더와 변경 범위를 쓴다.
- 새 세션에는 저장소 경로, 단계 번호, 인수인계 위치와 필요한 상대 프로젝트의 SHA만 우선 전달한다. 전체 대화나 긴 로그는 복사하지 않는다. 독립 리뷰라면 구현자의 결론 대신 검토할 조건과 증거를 전달한다.
- 새 세션은 공통 원칙과 해당 단계, 관련 설계 절을 읽고 실제 파일·브랜치·변경분을 확인한 뒤 이어 간다. 이전 세션과 같은 파일을 동시에 수정하지 않는다. 대상이 달라진 검사는 다시 실행한다.
- 자동으로 세션을 열 수 없는 환경에서는 복사 가능한 시작 문구를 남긴다. 예시로 “이 저장소의 AGENTS.md와 TASKS.md의 지정 단계 및 인수인계를 확인하고, 관련 DESIGN.md 절을 참고해 다음 미완료 작업부터 진행해줘.”를 사용하고 실제 경로와 단계 번호를 덧붙인다.

### 두 저장소의 작업 순서

| 순서 | 서비스 | HA 통합 | 다음 단계로 넘길 결과 |
|---|---|---|---|
| 1 | S0 | H0 | 첫 로컬 커밋 후 빈 GitHub 저장소 생성, 원격·기본 브랜치 확정 |
| 2 | S1 | H1 | 서비스 API 예시와 통합 기본 구조. H2부터 S1의 계약 사용 |
| 3 | S2~S4 | H2~H4 | 모의 환경에서 각각 구현. 실제 연동 전에 서비스·통합 후보 SHA 고정 |
| 4 | S5 | H5 | 양쪽 로컬 회귀 시험과 공통 B01~B08 결과 |
| 5 | S6 | H6 | 원격 CI/CD와 패키징 검증. 공개 권한 없이 시험 가능한 단계까지 진행 |
| 6 | S7 | H7 | 양언어 사용 안내, 실제 설치 경로와 버전 호환표 |
| 7 | S8 | H8 | 같은 후보 조합의 설치·연동·제거 검증 후 배포 승인 확인 |
| 8 | S9 | H9 | 첫 출시는 서비스 공개·재설치 확인 후 통합 공개·HACS 설치 확인 |
| 9 | S10 | H10 | 배포 후 공동 확인, 장애 대응과 완료 기록 |

각 행에서 양쪽 작업은 동시에 시작할 수 있다. 상대 단계 전체가 끝나길 기다리지 말고 다음 순서로 합류한다.

1. S1에서 API 예시를 넘기면 H2는 모의 서버로 시작한다. H4까지 실제 SBC가 없어도 진행한다.
2. S5와 H5는 각각 로컬 검사를 끝낸 뒤 같은 두 SHA로 공동 시험을 한 번 수행한다. 배포 패키지가 필요한 B07은 이때 시험용 번들로 확인하고 S8·H8에서 최종 후보로 다시 확인한다.
3. S8이 공개 전 번들을, H8이 후보 ZIP을 준비하면 같은 환경에서 함께 설치한다. S9·H9의 공개 결과를 후보 시험의 선행 조건으로 두지 않는다. 커밋이 바뀌면 영향받은 검사와 패키지 검증을 다시 수행한다.
4. S10과 H10은 H9 완료 후 동일한 공개본 결과를 공유한다. 한쪽만 공개됐다면 그 사실과 미완료 단계를 남기고 공동 배포 완료로 표시하지 않는다.

첫 원격 생성 시 이미 존재하는 저장소는 소유자·이력·브랜치를 확인하고 보존한다. GitHub에서 README·LICENSE·.gitignore를 중복 초기화하지 않는다. 로컬 작업과 외부 공개를 구분한다. 원격 생성·공개 범위·push·태그·릴리스는 각 작업에 대한 기존 사용자 승인 범위를 확인한다. 공개 전에는 실제 자산을 설치할 수 있다고 안내하지 않는다.

### 완료 근거 작성법

각 단계에 두 저장소의 대상 SHA, 명령이나 실행 링크, 설치 버전·장비, 기대값과 실측값, 실패·미검증 범위, 재시험 결과를 남긴다. PR이나 릴리스 기록에 근거가 있으면 링크한다. 하드웨어가 없을 때는 모의 시험까지 진행하고 실기기 항목은 열어 둔다. B01~B08의 원문은 설계 문서의 **두 프로젝트 공동 인수 시험** 절을 따른다. 보안 정보와 실제 장치 식별값은 남기지 않는다.

## S0. 저장소 준비

- [x] 기존 Git 상태와 지침을 읽고 사용자 파일을 보존한다. 로컬 Git 초기화가 필요하면 문서 3개와 최소 제외 규칙을 검토해 첫 커밋을 만든다. 키·녹음·빌드 폴더가 포함되지 않아야 한다.
- [x] 최초 push 전에 eigger/bluadio 원격과 가시성을 확인해 연결한다. 최초 push 후 기본 브랜치, 이슈, Actions 권한, 릴리스 정책을 기록한다. 이후 변경은 작업 브랜치에서 진행한다.

로컬 main 9ae8028, development 분기. 사용자 승인 후 gh repo create로 eigger/bluadio 생성, PUBLIC 및 isEmpty=true와 origin 확인.

2026-12-30 사용자 승인 후 첫 push. main 9ae8028, development e49f115이며 원격 SHA와 로컬이 일치한다. 기본 브랜치는 main, 이슈 사용, Actions 기본 권한 read다. 릴리스 정책은 아래 태그 보호 규칙을 따른다. 태그와 릴리스는 만들지 않았다. push 전 전체 이력에서 비밀값과 실제 장치 주소가 없음을 확인했다.

### GitHub 정책 확인

사용자 승인 범위에서 eigger/chirp의 master 보호 및 eigger/blesession의 main 보호·릴리스 규칙을 비교했다. eigger/bluadio에 Protect release tags 규칙 30848122를 추가했다. refs/tags/v* 수정·삭제 금지, 우회 주체 없음, active 확인. Actions 기본 권한 read 유지, can_approve_pull_request_reviews=false 적용 후 재조회했다. 태그·릴리스는 수행하지 않았다. 당시 main 보호는 없었다.

이후 S6의 실제 검사 이름을 확인해 Protect main 규칙을 적용했다. PR 필수, 강제 push와 삭제 금지, 최신 main 기준 GitHub Actions 검사 4개(test 3개와 audio)를 요구하며 우회 주체는 없다. 2026-12-30 사용자 승인으로 자동 병합과 병합 후 브랜치 삭제를 켰다. 작업 브랜치 development는 먼저 추가한 Keep development 규칙 30867193으로 삭제만 막는다. [Dependabot 자동 병합](.github/workflows/dependabot-auto-merge.yml)은 chirp와 같은 조건으로 patch·minor만 필수 검사 통과 후 스쿼시한다. major는 직접 검토한다.

## S1. 실행 뼈대와 계약

- [ ] pyproject.toml, src/bluadio, tests, CLI와 설정 경로를 만든다. Python 하한과 지원 OS는 실제 번들 시험으로 고정한다. 설정 없는 빈 환경에서 시작·종료와 버전 표시를 확인한다.
- [x] API v1의 HTTP 경로 22개와 이벤트 예시를 버전 관리한다. 정상 응답, 401·403·404·409·412·422, 순서 누락, 만료, 중복 ID를 포함한다. H2가 참조할 커밋과 비밀 없는 fixture를 제공한다.
- [x] 시계, 상태 저장소, BlueZ, 오디오, 업데이트 실행기를 대체 가능한 경계로 분리하고 테스트에서 실제 호스트를 변경하지 않는지 확인한다.

H2 인수 기준은 로컬 3c3af75의 tests/fixtures/v1.json과 DESIGN.md S1 전송 형식 보충. tools/examples.py로 재생성한다. HTTP 22조합과 예시를 고정했으며 실제 구현 범위는 별도다. WSL2 Ubuntu x86_64 Python 3.14.4에서 uv sync 후 ruff check ., ruff format --check ., mypy src, pytest -q (3 passed). 빈 경로에서 CLI 버전과 SIGTERM 종료, 재시작 ID 유지, 가짜 장치 무호출 확인. Python 3.12 하한은 잠정이며 OS별 번들 미검증.

## S2. 설치 기반과 프록시 등록

- [ ] 전용 데이터 경로에서 SQLite 데이터, bridge_id와 인증서를 보존하고 상태를 복구한다. 재부팅·재설치·중단된 쓰기를 시험한다.
- [ ] mDNS, HTTPS 등록, 토큰 범위와 폐기, WebSocket snapshot·증분 이벤트, status/enroll/revoke/doctor를 구현한다. HA 미연결 상태에서는 임의 스캔과 연결을 시작하지 않는다.
- [ ] installer와 사용자 systemd 유닛의 사전 검사, 설치 내역, 이전 버전 복원, uninstall 및 --keep-data를 구현한다. 일반 사용자 실행과 반복 제거를 시험한다.

S2 진행 기록 / 6c38ac3 → 42c3a40 / Codex 구현, 별도 Codex 검토자 review가 인증·권한 변경을 정적 독립 검토. 다중 WebSocket 순차 종료 지연을 동시 종료로 수정. WSL2 Ubuntu Python 3.14.4에서 ruff check ., ruff format --check ., mypy src, pytest -q 6 passed, uv build --wheel --offline 성공. 임시 OpenSSL 인증서와 모의 HA로 HTTPS 지문 고정, 코드 만료·5회 제한, 타 관리자·다른 키 거부, 재인증과 폐기, snapshot 일치와 평문 거부 확인. 다중 종료는 모의 연결 3개로 검증. 실제 HA 공동 시험과 ARM64 번들은 미실행.

S2 후속 / 7fb793f → c17036f → 2ce2c46 / Codex 구현, 별도 Codex 검토자 review가 영속화와 권한 변경을 독립 검토. 원격 DELETE가 로컬 코드까지 무효화한 문제와 복원한 SQLite 파일 권한·링크 검증 누락을 수정하고 변경분 재검토 완료. 로컬 revoke는 코드도 폐기한다.

- WSL2 Ubuntu x86_64 Python 3.14.4에서 ruff check ., ruff format --check ., mypy src, pytest -q 22 passed, uv build --wheel --offline 성공. v1 DB 마이그레이션, 트랜잭션 도중 os._exit 이후 복구, 인증서 손실·교체 시 자동 신뢰 거부, 모의 IPv4 mDNS 광고·해제 확인. 실제 LAN, 전원 차단, OS 재부팅, 재설치, Pi 시험은 남았다.
- 서비스 2ce2c46 + hass-bluadio 4b50698 api.py. 서비스 CLI가 PATH에 있는 상태에서 각 HA 환경의 python -B tools/ha_smoke.py ../hass-bluadio/custom_components/bluadio/api.py 실행. HA 2026.6.4, 2026.10.4, 2026.12.4 모두 HTTPS 등록, REST와 WS snapshot, discovery.settings, 재시작 후 지문·토큰 유지, 로컬 폐기 후 401 통과. 실제 클라이언트 전송 계층만 사용했다. 전체 HA 설정 흐름과 B01~B08은 미실행.
- H2 참고 변경. 7fb793f fixture에서 예시 hci0를 adapter-demo로 바꾸고 설계의 어댑터 필드를 보충했다. 메서드와 경로는 동일하다. 현재 HA는 최초 지문과 코드 모두 입력한다. 사용자 요청에 따라 HA가 등록 전 인증서 지문을 자동 표시하고 사용자가 대조·확인 후 코드만 입력하도록 상대 프로젝트에 반영 필요. 확인 전 코드를 전송하지 않는다.
- 개발 실행은 uv sync --locked 후 uv run bluadio serve, 별도 터미널에서 uv run bluadio enroll 또는 status, doctor, revoke. 기본 127.0.0.1:8787, LAN 시험 시 --host에 해당 IPv4를 지정한다. 등록값을 로그에 남기지 않는다. 인증서는 최초 자동 생성·보존까지 구현했다. 인증서 교체 절차와 장기 갱신 정책은 미확정이다.

### S2 사용자 설치와 자동 시작 시험

- [x] 1ab31be → 6b1d28c → 530e470에서 Linux 단일 실행 파일, install/preflight/uninstall, 사용자 systemd 유닛과 default.target.wants, 시작 실패 시 이번 설치 철회, 등록 정보 제외 보존, 일반 사용자 재설치와 반복 제거 시험을 구현했다. [시험 안내](INSTALL.ko.md)
- Codex 구현, 별도 Codex 검토자 review가 파일 변경 범위와 중단 복구를 정적 독립 검토했다. 유닛 파일 유실 시에도 실제 systemd FragmentPath와 상태를 확인하도록 수정하고 상위 디렉터리 쓰기 권한과 소유자를 검사했다. 표식 기록 중 중단 문제는 표식 포함 디렉터리의 원자적 게시로 수정했다. 세 지적 모두 변경분 재검토 완료.
- WSL2 Ubuntu 26.04 x86_64 Python 3.14.4, 530e470에서 ruff check ., ruff format --check ., mypy src, pytest -q 46 passed. sh tools/build-linux.sh 후 python tools/install_smoke.py dist/bluadio 통과. systemd-analyze --user verify와 systemd-run --user 임시 유닛으로 실제 실행 파일과 HTTPS 401 응답, 인증서 대조, 재시작 지문 유지, --keep-data 후 지문 교체, 기본 제거와 반복 제거 확인. 첫 수동 시험은 PrivateTmp로 /tmp 소켓이 격리돼 실패했다. 사용자 런타임 경로로 변경해 재검증했다.
- 호스트 사전 검사에서 BlueZ, PipeWire, WirePlumber, Bluetooth 오디오 플러그인이 확인되지 않아 실제 상시 설치를 하지 않았다. 시험 전후 Linger=no. 자동 시작 링크와 권한 분기, 실패·중단은 격리 시험이며 실제 로그인 전 부팅과 LAN 광고, ARM64/MPV 번들, 서명된 버전 전환·이전 버전 복원은 미검증이다. S2 상위 체크 유지. 이번 변경은 API 계약에 영향이 없으며 HA 공동 인수 시험은 별도다.

## S3. 검색·등록과 단일 실행

- [x] 내장·USB 어댑터 열거, 자동·수동 검색 공유, 후보 만료, 승인된 Just Works 페어링과 취소를 구현한다. 가짜 BlueZ 호출 기록에서 승인 전 Pair와 Connect가 0회여야 한다.
- [x] device_key, speaker_id, route_id와 name_revision 저장, 이름 수정·등록 삭제·선택적 bond 해제를 구현한다. 늦게 온 삭제가 새 경로를 건드리지 않아야 한다.
- [x] 임대 발급·갱신·취소·종료, 어댑터 용량, 영속 요청 중복 제거와 command_seq를 구현한다. 가짜 시계로 15초 만료, 20초 연결, 생성 전 취소, 재시작과 지연 명령을 시험한다.

### S3 구현 및 모의 검증 근거

체크 범위는 서비스 코드와 모의 시험이다. 실기기 및 실제 오디오 출력을 승인한 결과로 사용하지 않는다.

- 서비스 04a2968 → f0371a1 → 066c1ff / Codex 구현, 별도 Codex 검토자 review의 읽기 전용 독립 리뷰. BlueZ 연결 대기 취소 직후의 잘못된 종료 확인, 정지 직전 접수된 명령의 pending 잔류와 정지 조기 성공, 외부 Pair까지 취소할 위험을 수정했다. 재검토에서 중복 취소 시 격리 기록 유실을 발견해 재수정했다. 마지막 변경분 재검토에서 추가 중대 지적 없음.
- WSL2 Ubuntu x86_64, Python 3.14.7, dbus-fast 5.2.0. ruff check ., ruff format --check ., mypy src, pytest -q 67 passed. uv pip check는 셸 변수 전달 오류로 첫 실행이 실패했고 가상환경 Python 경로를 명시해 30개 패키지 적합 확인. sh tools/build-linux.sh와 python tools/install_smoke.py dist/bluadio로 갱신된 단일 파일의 격리 설치·제거 재검증 통과.
- tests/test_bluez.py에서 독립 dbus-daemon과 모의 org.bluez를 사용했다. BR/EDR 필터, RSSI 신호, 승인 전 Pair·ConnectProfile 0회, 기존 bond 재사용, 지정 대상 이외의 Agent 요청과 PIN 거부, 연결 대기 취소를 검증했다. 실제 컨트롤러의 Classic 지원·내장/USB 구분과 이어지는 프로필 동작은 실기기 확인 대상이다.
- tests/test_proxy.py에서 자동·수동 공유, 만료·취소, 동일 스피커 3개 경로, 같은 이름의 두 기기와 어댑터별 점유, 세대·명령 역전, 변경된 중복 ID, 생성 전 취소, 15초 만료·갱신·20초 대기 한도, USB 제거, 재시작 후 unknown 및 격리, 과거 삭제 재전송과 별칭을 검증했다. 실제 MPV는 아직 연결하지 않았다. 오디오 백엔드가 없으면 play_url은 sink_missing으로 종료한다.
- 서비스 066c1ff + hass-bluadio 6e363b7. 각 HA 환경에서 PYTHONPATH=src:tests python -B tools/ha_proxy_smoke.py ../hass-bluadio/custom_components/bluadio 실행. HA 2026.6.4, 2026.10.4, 2026.12.4 통과. 실제 api.Client와 sessions.Sessions, 독립 HTTPS/WS 3개, 서비스별 SQLite 사용. HA 저장소와 엔트리, BlueZ·오디오는 대역이다. 3개 경로의 동일 키, 승인 전 연결 0회, 중복 페어링 요청당 job 하나, 선택 경로만 재생 호출 1회, 종료 미확인 인계 차단 후 확인 시 인계 성공을 확인했다. 전체 HA UI·재부팅·실제 재생을 포함한 B01~B08은 미완료다.
- HA 연동 메모. 생성보다 DELETE가 먼저 오면 서비스가 알 수 있는 lease_id, bridge_id, generation, device_key로 취소를 영속화한다. 기존 HA Sessions.matches는 이 경우에도 speaker_id, adapter_id까지 요구해 안전하게 격리하지만 자동 복구가 막힐 수 있다. 두 저장소 공동 시험에서 이 응답의 구분과 인계 조건을 확정한다. HA 저장소 파일은 변경하지 않았다.
- 실기기 별도 시험은 S5에서 Raspberry Pi 내장/USB 단독·병용, BLE 전용 제외, 무인 부팅, 방별 출력, 전원·동글 제거 및 실제 Just Works 거부·취소를 수행한다. 다음 구현은 S4의 허용 출처 다운로드와 MPV 전용 출력 검증이다.

## S4. 재생과 유지보수

- [ ] 허용 출처 미디어 전달, MPV JSON IPC, 대상 PipeWire 노드 검사와 전환 방지, 독립 볼륨, 재생·정지·종료 이벤트를 구현한다. 아래 사전 시험을 회귀 시험으로 전환한다.
- [ ] 전원 단절과 USB 제거 시 해당 경로만 정리한다. 종료 코드 0에도 출력 소멸을 감지하고 기본 출력 우회를 차단한다.
- [ ] 서명된 릴리스 조회, CLI와 HA 업데이트, 유지보수 잠금과 롤백을 구현한다. 테스트 키로 변조·공간 부족·전원 차단을 재현한다. 실배포 키는 사용하지 않는다.

### S4 재생 구현 근거 (업데이트 제외)

상위 체크는 유지한다. 재생 코드와 가상 출력 시험까지 마쳤다. 실제 A2DP 확인이 남았다. 서명 업데이트와 롤백은 아래 별도 절에 기록한다.

- 대상은 3d8f784 → 009bf2f다. src/bluadio의 media.py, graph.py, player.py를 추가하고 proxy.py, runtime.py, cli.py, host.py를 연결했다. 동작 기준은 DESIGN.md의 S4 절에 있다. GitHub 후원 설정 .github/FUNDING.yml은 eigger의 다른 저장소와 같은 값으로 추가했다.
- Claude 구현, 구현에 참여하지 않은 별도 Claude 검토자의 읽기 전용 독립 리뷰. 지적 5건을 모두 채택했다. (1) 프로세스 종료를 확인하지 못해도 임대가 해제될 수 있던 문제, (2) 곡이 끝난 직후의 음량 명령이 성공한 재생을 실패로 바꾸던 문제, (3) 아주 짧은 음원의 이벤트 순서 역전, (4) 연결 시간 초과 사유 유실, (5) 겹친 정지가 새 재생을 목록에서 지울 수 있던 문제. 각각 회귀 시험을 추가했다. 변경분 재검토에서 (1)(2)(3)(5) 해결을 확인했다. (4)는 드문 순서 하나가 남아 추가로 수정하고 회귀 시험으로 확인했다. 이 마지막 수정은 자체 검토다.
- WSL2 Ubuntu 26.04 x86_64, Python 3.14.7에서 ruff check ., ruff format --check ., mypy src, pytest -q 94 passed. sh tools/build-linux.sh와 python tools/install_smoke.py dist/bluadio 통과.
- python tools/audio_smoke.py <압축 해제 경로> 통과, 약 32초. MPV 0.41.0, PipeWire 1.6.2, WirePlumber 0.5.13을 독립 D-Bus에서 실행했다. PipeWire 도구는 Ubuntu 공식 deb 6개를 ~/bluadio-audio-lab에 풀어 사용했고 시스템에는 설치하지 않았다. 짧은 WAV·MP3·Opus·FLAC, 출처 거부와 401·403·404, 재생목록 4종의 외부 요청 0회, 없는 스피커, 모니터에서 측정한 음량·음소거·일시정지, 음원 중단, 재생 중 출력 제거 시 다른 출력 무음과 무관한 재생 유지, 중간 출력 경로, 서비스 SIGKILL 후 MPV 잔류 0개, 자연 종료 후 임대 해제를 확인했다. 별도 수동 시험에서 22초 일시정지 후 재개도 확인했다.
- 첫 시도에서 WirePlumber가 대상이 잠시 준비되지 않은 사이 스트림을 제거했다. node.linger=true로 변경해 재검증했다.
- 서비스 변경분 + hass-bluadio 6e363b7로 tools/ha_proxy_smoke.py를 HA 2026.10.4에서 통과했다. 2026.6.4와 2026.12.4 환경은 찾지 못해 이번 변경으로 다시 실행하지 않았다.
- 미검증 범위는 실제 Bluetooth 스피커와 A2DP 끝음 보존, 동글 제거, 두 어댑터 동시 출력, 구버전 MPV·WirePlumber, ARM64다. 가상 시험의 PipeWire Device 객체는 대역이다. 다음 작업은 실기기 재생 확인이다.

### S4 서명 업데이트와 롤백 근거

상위 체크는 유지한다. 테스트 키와 x86_64 시험 번들로 확인했다. 실제 배포 키, 배포 주소와 공개 릴리스는 만들지 않았다.

- 대상은 67a1177 위의 변경분이다. src/bluadio의 release.py(서명 목록과 다운로드), update.py(전환 기록과 복구), maintenance.py(서비스 쪽 잠금)를 추가하고 install.py, host.py, runtime.py, proxy.py, ledger.py, api.py, cli.py를 연결했다. DB 스키마는 5이며 기존 등록에는 업데이트 권한을 주지 않는다. 동작 기준은 DESIGN.md의 S4 서명 업데이트 절에 있다.
- WSL2 Ubuntu 26.04 x86_64, Python 3.14.7에서 ruff check ., ruff format --check ., mypy src, pytest -q 159 passed. 다른 키·본문 변조·서명 손상, 해시 불일치, 크기 초과, 공간 부족, 지원하지 않는 API·CPU·glibc, 전환 각 단계에서의 중단과 재개, 권한 없는 요청, 같은 요청 재전송, 동시 임대 요청을 포함한다.
- python tools/update_smoke.py <작업 폴더> 통과, 약 105초. 시험 번들 1.0.0과 2.0.0을 만들고 격리된 사용자 systemd 세 개에서 실행했다. 변조 파일 거부, API 원격 업데이트 후 등록·브리지 ID 유지, 로컬 롤백, 전환 중 전체 프로세스 SIGKILL 후 자동 복구, 시작하지 못하는 버전의 자동 복구, 제거 후 잔여 파일 0개를 확인했다.
- python tools/audio_smoke.py, tools/ha_proxy_smoke.py(HA 2026.10.4, hass-bluadio 6e363b7), tools/install_smoke.py 통과. HA의 업데이트 화면에서 직접 누르는 시험은 하지 않았다.
- Claude 구현, 구현에 참여하지 않은 별도 Claude 검토자의 읽기 전용 독립 리뷰. 지적 9건을 모두 채택했다. 높음은 (1) 다운로드 중 디스크가 가득 차면 잠금이 풀리지 않고 서비스가 다시 시작하지 못하던 문제, (2) 정리 중 오류가 나면 잠금이 남던 문제, (3) 로컬 롤백과 서비스 시작이 겹치면 복구용 파일이 지워지던 문제다. 보통은 (4) 중단된 DB 사본에 등록 비밀이 남던 문제, (5) 중단된 로컬 롤백이 다음 롤백을 막던 문제, (6) 복구 실패 후 실행 파일을 지우던 문제다. 낮음은 되돌린 뒤의 백업 잔류, 누락된 상태 이벤트, 부정확한 오류 안내다. 각각 고치고 회귀 시험을 추가했다. 이 과정에서 미완료 업데이트 뒤 제거가 새 스키마를 거부하던 문제도 고쳤다. 변경분 재검토에서 9건의 해결을 확인했다. 재검토에서 새로 나온 중간 1건(전환 중 디스크가 가득 차면 전환을 되풀이하던 문제)과 낮음 3건도 수정하고 회귀 시험을 추가했다. 이 마지막 수정은 자체 검토다.
- 미검증 범위는 실제 전원 차단과 SD 카드, ARM64, 실제 Bluetooth 어댑터가 있는 상태 검사, GitHub Releases에서의 다운로드다. SIGKILL 시험은 디스크 캐시 유실을 재현하지 않는다. 배포용 trust.json과 서명 절차는 S6에서 다룬다.

## S5. 통합 전후 테스트

- [x] 격리 환경에서 ruff check ., ruff format --check ., mypy src, python -m pytest -q, python -m pip check, python -m build를 실행한다. 생성한 wheel을 새 환경에 설치하고 CLI를 실행한다.
- [ ] H5와 후보 SHA를 맞춰 실제 HTTP·WebSocket으로 B01~B08을 시험한다. 모의 프록시 3대, 두 어댑터, 동명 기기, 네트워크 분할, 취소 경합과 중복 재생을 계측한다.
- [ ] Pi에서 깨끗한 설치, 무인 부팅, 내장·동글 단독 및 병용, Wi-Fi·LAN, 짧은 TTS와 장시간 재생, 업그레이드·제거 전후를 기록한다. 시험하지 않은 단일 어댑터 다중 출력은 활성화하지 않는다.

### S5 검증 기록

- 서비스 5425076 + 작업 폴더 tests/test_audio.py, tools/ha_proxy_smoke.py 변경. 상대 프로젝트 hass-bluadio 558abf5. Codex 구현 및 자체 검토. 서비스 런타임 변경 없음.
- macOS ARM64에서 초기 pytest 104 통과, 55 실패. Linux 부팅 ID와 glibc 등에 의존한다. macOS에서 Ruff, mypy, build, pip check와 별도 Python 3.12 wheel CLI는 통과했다.
- Debian trixie ARM64 컨테이너 일반 사용자로 Python 3.12 최소 직접 의존성, 3.12 및 3.14 잠금 버전에서 각각 159 passed. 최소 조합에서 초기 시험 경로 누락을 바로잡고, 10ms 후에도 draining이던 사례는 최대 2초 동안 실제 released 상태를 기다리도록 회귀 시험을 수정했다. [CI 절차](.github/workflows/ci.yml) 참고. 3.14에서 Ruff 검사·포맷, mypy src, pytest 159 passed, pip check, python -m build, 새 환경 wheel 설치 및 pip check, CLI 0.1.0.dev0 확인.
- B01~B04, B08 일부. HA 2026.6.4, 2026.10.4, 2026.12.4별 독립 환경에서 서비스 설치 후 HA 저장소에서 BLUADIO_SOURCE를 서비스 절대 경로로 설정하고 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p pytest_asyncio.plugin --asyncio-mode=auto -q tools/test_live.py 실행. 각 2 passed, 경고 7개. 일반 HA 단위 시험 플러그인이 로컬 소켓도 차단해 이 연동 시험에서만 자동 로드를 껐다. 실제 HA 엔트리, HTTPS/WS 3대, 등록·재로드·제거와 선택 경로 재생 1회 확인. BlueZ와 오디오는 대역이다.
- S3의 tools/ha_proxy_smoke.py에서 HA 저장소 대역을 Records로 갱신하고 각 서버의 WS snapshot을 세션 초기 상태로 전달했다. 세 버전에서 승인 전 연결 0회, 중복 요청, 미확인 정지 중 인계 거절과 확인 후 인계 통과.
- B05·B06 일부. MPV 0.40.0, PipeWire 1.4.2, WirePlumber 0.5.8. 컨테이너의 고아 프로세스 회수 문제와 시험 도중 환경 교체 문제를 분리했다. 고정 환경에서 tini -s -- .venv/bin/python tools/audio_smoke.py 통과. 가상 출력 제거, 음량, 출처 거절, 짧은 음원과 종료 후 해제 확인. 실제 A2DP와 전체 장애 조합, 사용자 systemd에서 B07 재검증은 남았다.

## S6. CI/CD 구현

- [ ] DESIGN의 ci.yml, audio.yml, release.yml과 Dependabot을 구성한다. 최소 의존성·지원 버전·가상 오디오를 분리한다. actionlint와 실제 PR의 검사 결과를 확인한다.
- [ ] ARM64 번들 빌드, 체크섬·서명 검증, 공개하지 않는 패키징 시험을 자동화한다. 잘못된 버전·서명과 누락된 자산에서 실패하는지 확인한다.
- [ ] 실제 검사 이름으로 필수 상태 검사를 설정하고 배포 권한과 비밀 접근을 분리한다. 예약·수동 실행과 실패 시 로그의 민감값 제거를 확인한다.

### S6 진행 기록

- 기준 5425076 + .github/workflows, .github/dependabot.yml, tools/package_smoke.py. Codex 구현, 배포 경로 관련 별도 Codex 검토자 review의 읽기 전용 독립 리뷰. 태그 실행 시 실제 ref 대조, 누락 자산 거절, 사용자 systemd 세션 사전 확인을 반영하고 변경분 재검토 완료.
- actionlint 1.7.12 통과. Debian ARM64에서 sh tools/build-linux.sh 및 .venv/bin/python tools/package_smoke.py 통과. 개발판은 파서 시험용 안정 버전 메타데이터를 사용한다. 임시 키, 잘린 서명, 아카이브 누락, 압축 해제 및 바이너리 일치 확인. CANDIDATE_TAG=v0.1.0은 개발판에서 거절됐다.
- release.yml은 수동으로만 실행한다. 압축 파일을 artifact로 올리고, main에서 베타 태그를 지정했을 때만 draft prerelease를 만든다. 공개는 수동이다. 배포용 trust.json, 보호된 서명, draft 실행은 미완료다.
- ci.yml과 audio.yml은 PR과 main에서 실제로 통과했다. e73c106의 [CI](https://github.com/eigger/bluadio/actions/runs/52689265313) · [Virtual audio](https://github.com/eigger/bluadio/actions/runs/52689265319). 다음 단계는 release.yml의 수동 실행이다.

#### 한 줄 설치와 제거

- 대상은 492cec1 위의 변경분이다. tools/install.sh, tools/installer.py, tests/test_install_script.py를 추가하고 host.py, package.py, package_smoke.py, ci.yml을 고쳤다. 소유자가 정한 서명 없는 베타에서도 쓸 수 있게 그 버전의 해시를 고정하는 방식을 함께 둔다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 217 passed, Ruff 검사·포맷, mypy src, ShellCheck, build-linux.sh와 package_smoke.py 통과. 스크립트 시험은 변조된 목록과 압축 파일, 다른 키, 맞지 않는 CPU·glibc, 잘린 스크립트, 패키지 누락, root 실행, 반복 제거를 포함한다.
- systemd를 켠 일회용 Debian에서 임시 키로 서명한 번들과 package.py가 만든 0.1.0b1 베타를 각각 로컬 HTTPS로 받아 한 줄 명령을 실행했다. 동의 거절, 설치, 재실행, --keep-data 제거, 남은 기록 제거, 반복 제거가 동작했다. 제거 후 홈 폴더 파일, 활성화된 사용자 유닛, 실행 중인 사용자 서비스, 패키지 목록이 설치 전과 같았다. 새 계정이라 없던 ~/.config/systemd/user, ~/.local/bin, ~/.local/share는 빈 폴더로 남는다. 로그인 전 시작 설정은 설계대로 남는다. bluetooth.service는 대역이다.
- 이 시험에서 polkit이 없는 시스템의 로그인 전 시작 오류가 엉뚱한 점검을 안내하는 문제를 찾아 실행할 명령을 표시하게 고쳤다. 실패한 설치는 되돌려졌고 빈 공용 폴더만 남았다.
- 미검증 범위는 GitHub Releases에서의 다운로드, Raspberry Pi, x86_64, 실제 Bluetooth 어댑터다. 베타를 공개하기 전이라 실제 주소로는 설치하지 못했다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 0b98553을 읽기 전용으로 검토했다. 차단 문제 없음, 수정 권고 3건(같은 CPU용 파일이 여럿일 때의 선택, 정식이 아닌 서명 버전 허용, SIGPIPE 뒤 임시 폴더 잔류)과 안내 문구를 고치고 시험을 추가했다. 베타 방식을 더한 5c70475를 같은 검토자가 다시 확인해 병합 가능으로 판정했다. 이후 스크립트의 베타 버전 확인과 안내 문구 수정은 자체 검토다. package.py가 install.sh를 쓰는 부분은 자동 시험 없이 실제 패키징으로 확인했다.

#### 고정 설치 주소

- 대상은 c0b7789 위의 변경분이다. 루트 install.sh와 tests/test_find_release.py를 추가하고 안내 주소에서 버전을 뺐다. 정식판이 있으면 정식판을, 없으면 가장 최근 베타를 사용한다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 231 passed, Ruff, mypy src, ShellCheck 통과. 릴리스 선택 시험의 GitHub 응답은 대역이다.
- 실제 GitHub에서는 공개 릴리스가 없다는 안내와 임시 파일 정리를 확인했다. 정식판 다운로드 경로는 저장소와 파일 이름만 바꿔 eigger/chirp 릴리스로 확인했다. 실제 베타를 찾아 설치하는 과정은 공개 후에 확인한다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 2ac9383을 읽기 전용으로 검토했다. 설치 파일이 빠진 정식판이 있으면 서명 없는 베타로 넘어가던 문제와 안내 문구를 고치고 시험을 추가했다. 정식판을 처음 낼 때는 install.sh를 반드시 첨부한다.

#### 서명 배포 준비

- 대상은 5de1fc5 위의 변경분이다. tools/new-key.sh, tools/sign_release.py, tests/test_signing.py를 추가하고 package.py, installer.py, release.yml을 고쳐 정식 태그의 서명과 draft를 지원한다. 버전은 0.1.0이다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 254 passed, Ruff, mypy src, ShellCheck, actionlint 1.7.12 통과. 임시 키로 0.1.0과 0.1.1을 빌드하고 package_smoke.py, package.py, sign_release.py의 서명과 확인을 실행했다. GitHub CLI는 대역이다.
- systemd를 켠 같은 컨테이너에서 github.com을 로컬 HTTPS 서버로 바꾸고 고정 주소 한 줄로 변조된 파일 거절, 0.1.0 설치, 0.1.1 자동 업데이트, 0.1.0 되돌리기, 제거를 확인했다. bluetooth.service는 대역이다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 87ded24를 읽기 전용으로 검토했다. 다른 컴퓨터에서 실행하면 GitHub의 기존 키를 덮어쓰던 문제와 release.json의 일부 값만 확인하고 서명하던 문제를 고치고 시험을 추가했다.
- 0.1.0b1은 5de1fc5에서 2026-12-30 공개했고 실제 GitHub 주소로 설치, 재설치, 제거를 확인했다. 공개 직후 약 1분은 API 목록에 나오지 않았다.
- 배포 환경의 libstdc++가 glibc 2.38을 요구한다. release.json에는 빌드 시스템의 2.39를 적어 Debian 12를 거절한다.
- 소유자가 실기기 시험 전에 정식판을 내기로 결정했다. S8의 B01~B08 실기기 근거는 없으며 릴리스 노트와 README에 적는다. 소유자가 실제 키를 만들었다. release 환경은 main만 허용하고 소유자 승인을 요구하며 관리자 우회가 꺼진 것을 확인했다. 서명 작업은 아직 실행하지 않았다.

#### 0.1.0 공개와 0.1.1 설치 개선

- 0.1.0은 fa613e9에서 소유자 승인 후 서명해 2026-12-30 공개했다. [서명 작업](https://github.com/eigger/bluadio/actions/runs/52702924086)이 성공했고 초안 파일로 설치, 베타에서 전환, 변조 거절, Debian 12 거절을 확인했다. 공개 후 실제 GitHub 주소로 Debian 13 ARM64 컨테이너에서 설치, 업데이트 확인, 제거를 확인했다. 공개 직후 1분 미만은 베타가 설치됐다. GitHub 반영 지연이다.
- 소유자의 Raspberry Pi에서 0.1.0 설치를 처음 시도했다. mpv 누락 안내 뒤 `Unsafe path /home/pi/.config`로 멈췄다. 폴더 이름만 나오고 고칠 명령이 없어 한 번에 설치할 수 없었다. 설치 완료와 재생은 아직 확인하지 않았다.
- 0.1.1은 동의를 받아 필수 패키지를 설치하고, 본인만 속한 기본 그룹의 쓰기 권한을 허용하며, 그 밖의 쓰기 권한은 물어보고 거둔다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 267 passed, Ruff, mypy src, ShellCheck 통과. 필수 패키지가 없는 systemd Debian에서 실제 apt로 거절과 동의를 확인했다. 새로 빌드한 프로그램으로 ~/.config 권한 775, 777, 다른 소유자, 터미널 없음을 확인했다. bluetooth.service는 대역이다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 e190b17을 읽기 전용으로 검토했다. 목록에 나오지 않는 구성원이 있는 공용 그룹과 ACL을 안전하다고 보던 문제, openssl이 없을 때 시스템 확인보다 패키지 설치가 앞서던 문제, 패키지 설치 후 오류 문구를 고치고 시험을 추가했다.
- 소유자의 Raspberry Pi에서 0.1.0 설치와 HA 등록을 마쳤다. 스피커 검색은 어댑터 전원이 꺼져 있어(Powered: no) 실패했다. `rfkill unblock` 직후 `power on`은 Busy였고 잠시 뒤 켜졌다.
- 소유자 요청으로 설치 스크립트가 차단을 풀고 서비스가 어댑터를 켜게 했다. pytest 279 passed. rfkill은 가짜 폴더와 명령으로, 전원 켜기는 가짜 BlueZ를 둔 실제 D-Bus로 시험했다. 실제 어댑터에서는 아직 확인하지 않았다.
- 독립 리뷰 — 같은 검토자가 c0adf87을 읽기 전용으로 검토했다. 켜진 직후 사용자가 끈 어댑터를 다시 켜던 문제, HA 제한 시간을 넘길 수 있던 응답, 일부러 꺼 둔 어댑터까지 켜던 동작과 sudo 사용 설명을 고쳤다. ebaf877 재검토에서 나온, 쓰던 어댑터를 끄면 꺼 둔 다른 어댑터를 켜던 문제도 고쳤다. 440aa2b에서 병합 가능 판정을 받았다.
- 소유자의 스피커는 페어링 전 A2DP Sink를 광고하지 않아 통합 0.1.0이 목록에서 숨겼다. 서비스는 찾아서 unknown으로 보낸다. hass-bluadio 0.1.1에서 고쳤다. 실제 페어링과 재생은 아직 확인하지 않았다.
- 0.1.1은 f5e0795에서 소유자 승인 후 [서명](https://github.com/eigger/bluadio/actions/runs/52707397346)해 2026-12-30 공개했다. systemd를 켠 Debian 13 ARM64 컨테이너에서 초안 파일로 0.1.0에서 업데이트, 되돌리기, 변조 거절, 그룹 쓰기 권한이 있는 홈에서 새 설치, 차단 해제, 재실행, 제거를 확인했다. 공개 후 실제 GitHub 주소로 설치, 업데이트 확인, 제거를 확인했다. bluetooth.service와 rfkill 파일은 대역이다.
- 짝이 되는 hass-bluadio 0.1.1을 같은 날 공개했다. 실제 스피커의 페어링과 재생은 아직 확인하지 않았다.

#### 0.1.2 첫 실기기 페어링 실패 수정

- 소유자의 Raspberry Pi에서 통합 0.1.1로 스피커를 승인했으나 두 번 모두 bond_missing으로 실패했다. 후보는 600초 유효하지만 BlueZ는 미등록 기기를 약 30초 뒤 잊는다. 승인할 때 다시 찾도록 고쳤다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 288 passed, Ruff, mypy src 통과. 기기가 사라진 뒤 승인하는 경우를 가짜 BlueZ를 둔 실제 D-Bus로 시험했다. 실제 스피커에서는 아직 확인하지 않았다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 ec3d0a8을 읽기 전용으로 검토했다. 재검색 뒤 페어링이 늦으면 결과를 모르는 상태가 되어 재부팅까지 어댑터가 잠기던 문제와 검색 실패를 스피커 문제로 알리던 점을 고쳤다. af59f0b에서 병합 가능 판정을 받았다. 응답하지 않는 스피커의 페어링을 취소하면 정리에 최대 32초가 걸리는 점은 다음 버전에서 고친다.
- 소유자가 같은 Raspberry Pi에서 bluetoothctl로 직접 페어링하면 성공했다. PIN은 필요 없었다. 검색을 켜 둔 채 HA에서 승인해도 실패한 원인은 아직 모른다.

- 소유자 승인으로 0.1.2를 공개했다(28b6fd7, 실행 52728529371). 공개 전 Debian trixie ARM64 systemd 컨테이너에서 0.1.1 → 0.1.2 업데이트, 되돌리기, 새 설치, 제거를 확인했다. 압축 파일에 1바이트를 더하거나 바꾼 경우와 목록을 바꾼 경우 모두 설치 전에 거부했다. 공개 주소의 파일은 검증한 파일과 같다.
- 소유자 결정으로 release 환경의 승인자 설정을 제거했다(2026-12-30). 서명 작업은 main에서만 실행되고 결과는 계속 초안으로 남는다. main 전용 규칙과 관리자 우회 금지는 유지했다.

#### 0.2.0 터미널 명령

- 소유자 요청으로 HA 없이 검색, 페어링, 시험 재생, 정지, 제거와 로그 확인을 하는 명령을 추가했다. HA의 임대와 세대는 바꾸지 않는다. Claude 구현.
- Debian trixie ARM64 컨테이너, Python 3.14에서 pytest 302 passed, Ruff, mypy src 통과. 실제 MPV·PipeWire로 시험음과 파일을 재생하고 지정한 가상 스피커에만 소리가 나는 것을 측정했다. 묶은 실행 파일로 systemd 컨테이너에서 각 명령의 응답을 확인했다. 이 컨테이너에는 BlueZ가 없어 검색·페어링은 모의 Bluetooth로만 시험했다.
- 독립 리뷰 — 구현에 참여하지 않은 Claude 검토자가 8133750을 읽기 전용으로 검토했다. 연결이 늦게 끊기거나 정리 중에 취소하면 어댑터가 재시작까지 잠기던 문제, 출력을 읽지 않는 터미널이 서비스 종료를 막던 문제, 삭제 취소와 문서 불일치를 고쳤다.
- 실제 스피커에서는 아직 확인하지 않았다.

- 0.2.0을 공개했다(15f4ea4, 실행 52732436494). 서명과 공개 주소의 파일을 확인했다. 이 버전으로 업데이트, 되돌리기, 제거하는 시험은 하지 않았다.
- 소유자의 Raspberry Pi에서 실제 스피커 연결은 성공했으나 시험음이 timeout으로 끝났다. MPV 시작이 3초를 넘으면 같은 결과가 나오는 것을 컨테이너에서 재현하고 제한을 20초로 늘렸다. Pi에서 실제 원인이 이것인지는 아직 확인하지 않았다.

S4 후속 · 0.3.0 진행 상태 / 구현 Claude Opus 5.6, 자체 리뷰만 함

- speaker 상태에 position과 duration을 추가했다. 파이프로 읽는 MP3·WAV·OGG·AAC에서는 MPV의 duration이 받은 분량만큼 커지는 것을 400초 음원으로 확인하고, 확정된 값만 보내게 했다.
- Debian 13 컨테이너에서 단위 시험 304개, 실제 MPV·PipeWire와 가상 스피커 시험(60초 WAV·MP3·OGG·FLAC의 위치와 길이 포함), Ruff, mypy를 통과했다.
- 실제 스피커와 Raspberry Pi의 메모리 사용량(버퍼 8MiB → 32MiB)은 확인하지 않았다.
- 0.3.0을 공개했다(34d5f05, 실행 52739266540). 서명과 공개 주소의 파일을 확인했다.

S4 후속 · 탐색 결과와 출력별 메모리 / 5e419a4 기준 작업 폴더, HA 479db44 / Codex 구현, 임대 유지와 명령 결과를 별도 Codex 검토자가 독립 리뷰

- 범위 밖·거절·시간 초과 시 임대와 재생을 유지하고 요청 실패를 기록한다. 탐색 가능 여부만 바뀌어도 이벤트를 발행한다. 독립 리뷰의 HA 결과 조회·취소 지적과 조치는 상대 작업표에 기록했다.
- Debian 13 arm64 컨테이너, 일반 사용자, Python 3.14, umask 0002에서 pytest 311개 통과. 설치용 임시 홈 권한을 고정하고 해당 시험을 0022와 0002로 각각 재확인했다. mypy src, Ruff 검사와 포맷 통과.
- 실제 MPV·PipeWire, 가상 출력으로 tools/audio_smoke.py 통과. 첫 실행은 컨테이너 PID 1이 종료된 MPV를 수거하지 않아 마지막 검사에서 실패했고 좀비 상태 확인 후 tini -s로 전체 재시험했다. --memory 별도 실행에서 1·2·4개 출력의 MPV 합산 RSS는 118.0·236.1·474.2 MiB였다. 공유 페이지 중복 포함, 순간 측정이다. Pi·실제 Bluetooth 및 장시간 끊김은 미검증이다.

S4 후속 · 0.3.1 업데이트 권한과 0.4.0 구간 이동 / 구현 Claude Opus 5.6, 자체 리뷰만 함

- 소유자 지시로 등록된 관리자는 별도 허용 없이 업데이트하게 했다(PR #15). 0.3.1은 따로 공개하지 않았다.
- 400초 WAV·MP3(CBR, VBR)·OGG·FLAC·M4A·WebM·AAC를 파이프로 읽어 받은 구간 안의 이동이 모두 되는 것을 확인했다. 받지 않은 구간은 MPV가 성공으로 답하고 이동하지 않았다.
- Debian 13 컨테이너의 단위 시험과 실제 MPV·PipeWire 시험(앞뒤 이동, 일시정지 중 이동, 범위 밖, 끝부분 이동)을 통과했다. 실제 스피커와 Pi 메모리는 확인하지 않았다.

## S7. README와 지원 체계

- [ ] README.md와 README.ko.md를 작성하고 양쪽 첫 설치·HA 연결·복구·삭제 명령을 새 사용자 세션에서 복사 실행한다. 실제 원격, 배지, 상대 프로젝트 링크와 명령 결과를 확인한다.
- [ ] LICENSE 결정, 제3자 고지와 재배포 검토, CHANGELOG.md, SECURITY.md, CONTRIBUTING.md, 이슈·PR 양식, 저장소 설명과 topics를 마친다.

### S7 진행 기록

- 5425076 기준 작업 폴더에 한·영 README, CONTRIBUTING, CHANGELOG, SECURITY, 제3자 의존성 목록과 버그·PR 양식 추가. Codex 자체 검토. HA 558abf5는 지문 직접 입력 방식이다. 원격 브랜치 확인 완료. 공개 릴리스가 없어 해당 배지를 보류했다. 서비스 저장소의 비공개 신고는 비활성 상태다.
- 라이선스는 MIT로 정하고 LICENSE와 번들 고지를 추가했다(2ba27b5, 492cec1).
- 남은 작업은 저장소 설정, 실제 CI 배지와 일반 사용자 설치·제거 전 과정 확인이다.

## S8. 출시 후보 확정

- [ ] H8과 지원 조합을 맞춘다. pyproject 버전·태그 예정값·릴리스 노트를 대조한다. 최종 SHA에 CI 전체가 성공하고 후보 번들의 B01~B08 근거가 유효해야 한다.
- [ ] 설치 스크립트, 버전별 ARM64 압축 파일, SHA256SUMS, release.json, release.json.sig의 이름·서명·내용을 확인한다. 별도 환경에서 직전 버전 복구를 시험한다. 최초 출시라면 시험용 이전 빌드를 사용했다고 기록한다.

## S9. 서비스 공개

- [ ] 공개 승인을 확인하고 검증한 SHA에 새 태그를 지정한다. 보호된 서명 작업으로 draft 자산을 준비하고 S8의 검증 대상과 동일한 빌드인지 확인한 뒤 공개한다.
- [ ] 실제 공개 URL에서 비인증 다운로드·검증·설치·재부팅·HA 연결을 다시 확인한다. H9에 태그와 URL, 해시, 지원 API, 결과를 전달한다. 설치 실패 시 H9를 보류한다.

## S10. 배포 후 확인

- [ ] H10과 공개본으로 첫 재생부터 제거까지 재검증한다. 실패 시 새 업데이트 제공을 중지하고 직전 정상 버전 복구 또는 최초 설치 제거 경로를 안내한다. 수정은 새 patch로 배포한다.
- [ ] 결과와 미해결 이슈를 정리한다. HA 앱은 별도 후속 작업으로 호스트 D-Bus·오디오 권한과 공존 검증 후 진행한다.

## 구현 전 사전 시험 기록

범위는 Windows WSL2 Ubuntu x86_64의 런타임 동작이다. Bluadio·HA 구현과 실제 Bluetooth 기기는 사용하지 않았다. 프로젝트 인수 시험 전체의 PASS로 집계하지 않는다.

| 시험 | 조건 | 실측 및 설계 반영 |
|---|---|---|
| B05 일부 · 없는 출력 | MPV 0.41.0, PipeWire 1.6.2, WirePlumber 0.5.13 policy 프로필, 독립 D-Bus와 가상 스테레오 출력 A/B | 존재하지 않는 장치를 지정해도 기본 설정에서는 A에 채널 링크 2개가 생겼다. 아래 보호 설정에서는 0개였다. 링크가 없어도 프로세스가 살아 있으므로 연결 시간 제한이 필요하다. |
| B05 일부 · 재생 중 제거 | 무음 WAV 두 개를 각각 A와 B로 재생한 후 A를 제거하고 약 0.8초 뒤 pw-dump로 링크 수를 비교 | 기본값에서는 B가 2개에서 4개로 증가했다. 보호 설정에서는 B가 2개로 유지되고 A의 MPV만 종료됐다. A의 종료 코드는 0이었다. 짧은 순간의 오출력 여부는 연속 계측이 필요하다. |
| B06 일부 · HTTP/IPC | 실제 MPV 한 프로세스, 로컬 HTTP 서버, 무음 출력, JSON IPC로 네 요청 순차 실행 | 240ms WAV 자연 종료, HTTP 403 오류, 5초 WAV 재생 중 정지, 240ms WAV 재재생의 end-file 사유는 차례대로 eof, error, stop, eof였다. HTTP 코드 판정은 다운로드 계층에서 수행한다. |

### 출력 보호와 후속 시험

- MPV를 --no-config --ao=pipewire --audio-device=pipewire/대상노드로 실행했다. 보호 조건은 해당 자식 프로세스에만 PIPEWIRE_PROPS='{ node.dont-fallback=true node.dont-reconnect=true node.dont-move=true node.follow-default-target=false }'를 전달했다. 시험용으로 압축 해제한 WirePlumber 설정에서 Snap 권한 모듈을 비활성화했다. 운영 호스트의 전역 설정을 바꾸지 않는다. [WirePlumber 연결 정책](https://pipewire.pages.freedesktop.org/wireplumber/policies/linking.html)
- 프록시는 대상 어댑터·스피커와 실제 출력 링크를 대조한다. 대상 소멸 시 정상 종료 코드보다 노드 제거 신호를 우선해 sink_missing을 보고한다. 잘못된 대상이나 시간 초과 시 MPV를 종료한다. HA는 명령 접수나 프로세스 생존만으로 playing을 표시하지 않는다.
- 재시험은 같은 조건에서 보호 설정 유무를 각각 비교한다. 실제 Pi에서는 동글 제거 직후부터 그래프 변경을 연속 기록하고 다른 출력으로 넘어간 오디오가 없는지 확인한다. 위 결과는 실제 A2DP 동시 송신이나 TTS 첫 음절 보존을 입증하지 않는다.
- B01~B04와 B07~B08은 서비스와 HA 통합의 실행 코드가 생기는 즉시 모의 BlueZ·가짜 시계·응답 유실을 사용하는 자동 시험으로 시작한다. B05·B06의 전체 판정은 실제 장치와 HA를 연결한 뒤 내린다.

## 미디어 플레이어 확장
- [x] M1 기존 8개 기능 회귀, 볼륨 단계와 메타데이터
- [x] M2 HA 대기열 6개 기능과 프록시 정상 종료 연동
- [x] M3 안내 방송과 복원, 교체·정지 우선
- [x] M4 오디오 검색
- [x] M5 사운드 모드 및 양쪽 호환성 검사
- [ ] 실기기에서 연속 재생, 안내 중 정지, 출력 경로와 필터 검증

M1–M5 검증 기록
- HA 2026.8.0 및 2026.10.4의 모의 프록시 환경에서 각각 239개 통과. 검색 응답을 사전으로 가정한 새 테스트가 양쪽에서 실패하여 SearchMedia.result로 수정 후 전체 재실행.
- macOS에서 Linux 전용 /proc 및 D-Bus 등 환경 차이로 프록시 121개 실패, 오류 10개. Debian 13 ARM64 Python 3.14에서 curl 설치와 가상환경 PATH 설정 후 최종 316개 통과. mypy src 및 두 프로젝트 Ruff 검사·포맷 통과.
- 독립 리뷰 지적에 따라 구버전의 자동 대기열 제한, 다음 음원 해석 실패 처리, 안내 실패 시 복원과 음소거 우선 동작을 수정했다. 모의 프록시에서 정상 종료와 오류 구분, 안내 중 음소거, 기존 디코더 복원 확인.
- 실제 mpv·PipeWire 가상 출력에서 세 가지 필터 설정과 음성 안내 후 같은 디코더의 재생을 확인했다. 최초 컨테이너에서 자식 프로세스 회수 검사 시간 초과 후 tini 하위에서 audio_smoke.py 통과. 이후 대기 중인 안내도 취소하도록 프록시 명령 처리를 보완하고 단위 테스트를 재실행했다. 실제 Bluetooth·원격 CI·배포 환경은 미검증.

## 업데이트 확인 주기와 즉시 확인

- [x] 확인 주기를 6시간으로, 첫 확인을 시작 후 5~30초로 바꿨다. 아직 결과가 없는데 실패하면 10분 뒤 다시 확인한다. POST /v1/update/check, checked_at, check_error를 추가했다. 실패하면 이전 결과를 유지한다.
- [x] Debian 13 컨테이너(Python 3.14, 일반 사용자)에서 파일을 나눠 전체 시험을 실행했다. dbus-daemon이 없어 실패한 test_private_dbus는 설치 후 통과했다. mypy src와 Ruff 통과.
- [x] 구현 Claude Opus 5.6, 구현에 참여하지 않은 별도 에이전트가 독립 리뷰했다. 차단 결함 없음. 확인 중 요청 취소, 업데이트 시작, 종료가 겹치는 경우를 모의 실험으로 확인했다.
- [ ] 실제 프록시에서 업데이트 직후 첫 확인과 HA 새로고침을 확인한다.

## 릴리스 게시로 배포

- [x] 소유자 요청으로 수동 실행·초안 검수 방식을 GitHub 릴리스 게시 방식으로 바꿨다. release 환경의 main 제한과 저장소 설정은 그대로다. 버전은 0.6.0이다.
- [x] 구현 Claude Opus 5.6, 별도 에이전트의 독립 리뷰. 끝난 릴리스를 다시 실행하면 배포한 파일이 바뀌는 차단 결함과 워크플로 변경·이전 버전 완료 시의 문제를 지적받아 수정했다. 보완은 자체 검토와 tests/test_release_ready.py로 확인했다.
- [x] actionlint 통과. 브랜치 시험 빌드 [52753183718](https://github.com/eigger/bluadio/actions/runs/52753183718)에서 ARM64 번들 생성과 설치 시험을 실행했다.
- [ ] v0.6.0 게시로 시작, 서명, 첨부와 최신 전환을 실제로 확인한다. 실제 프록시의 업데이트도 확인한다.

## 페어링 A2DP 연결 확인 및 기존 페어링 후보 표시

- [x] `Proxy.pair_task`가 A2DP 연결(`radio.connect`)을 확인한 뒤에만 경로를 저장하고 `speaker.added`를 발행하도록 변경했다(전체 제한 55초). 연결 실패 시 새 bond(`made=True`)만 정리하고, `radio_pending`으로 격리된 경우나 기존 OS bond(`made=False`)는 건드리지 않는다. 정리용 `radio.remove()`도 `radio_pending`으로 감싸고 `bond_missing`일 때는 원래 연결 실패 코드를 보존한다.
- [x] `BlueZ.bonded()`에서 주소 누락·`random` 주소 기기와 `"Adapter"` 누락 객체를 제외했다. 수동 검색(`POST /v1/scans`)은 `busy`/`maintenance`를 먼저 검사하고 `wake()`와 단일 8초 예산 안에서 `bonded()`를 조회해 `paired: true`로 해당 검색에만 포함한다(`only=scan_id`).
- [x] Linux Docker(`python:3.14-slim`, 비루트 사용자, `dbus-daemon`, `openssl`, `curl`)에서 `ruff check .`, `ruff format --check .`, `mypy src`, `pip check`, `pytest -q` **336개 통과**. `shellcheck install.sh tools/*.sh` 통과.
- [x] 구현에 참여하지 않은 별도 검토자가 독립 리뷰 후 차단 지적 2건(`45s` vs `55s` 통합 폴링 타임아웃 불일치, `POST /v1/scans` 8초 예산·`busy` 선검사·예외 처리)을 반영했고 재검토에서 `APPROVE`를 받았다.
- [ ] 실기기에서 페어링 중 A2DP 연결 확인, 실패 시 재추가, 이미 페어링된 스피커의 수동 검색·등록을 확인한다.

## 다중 프로필 스피커 연결 해제(`Disconnect`) 폴백

- [x] `BlueZ.disconnect()`에서 `DisconnectProfile(A2DP Sink)` 이후에도 `Connected`가 `True`이거나 프로필 해제가 실패(`adapter_unavailable` 제외)하면 `Device1.Disconnect()`로 전체 연결을 끊도록 수정했다. `STEPS`에 `"Disconnect"`를 추가해 로그/추적에 남기고, `Proxy.drain()` 제한 시간을 8초에서 12초로 올려 순차 해제 호출이 중간 취소되지 않게 했다.
- [x] 실기기(`B0:AA`)에서 `DisconnectProfile B0:AA done`이 0.2초 간격으로 반복되며 임대가 `draining`에 고정되던 문제의 근본 원인을 수정했다.
- [x] Linux Docker(`python:3.14-slim`, 비루트, `dbus-daemon`, `openssl`, `curl`)에서 `ruff check/format`, `mypy src`, `pip check`, `pytest -q` **340개 통과**. `shellcheck` 통과.
- [x] 별도 검토자의 독립 리뷰 차단 지적 2건(`drain()` 8초 → 12초 상향, `TimeoutError` 시 `Disconnect` 미호출 단언 추가)과 `adapter_unavailable` 즉시 재전달을 반영한 뒤 재검토에서 `APPROVE`를 받았다.
- [ ] 실기기(`B0:AA`)에서 재생 종료·정지·페어링 확인 직후 정상 해제되는지 검증한다.

## `AlreadyConnected` 허용 및 서비스 재시작 복구 테스트

- [x] `BlueZ.call()`에서 현재 `self.owner`가 `ConnectProfile`에 대해 `org.bluez.Error.AlreadyConnected`를 반환하면 오류(`disconnected`) 대신 이미 연결된 상태(성공)로 처리하도록 수정했다. 다른 `sender`는 기존대로 `TimeoutError`, 다른 메서드(`Pair` 등)는 기존대로 `Fault`로 처리한다.
- [x] `tests/test_proxy.py`에 서비스 강제 재시작 시 DB에 남은 `active` 임대가 `draining`으로 전환되고, BlueZ 준비 전 일시 오류 이후 다음 `tick()`에서 해제 확인(`termination_confirmed: true`) 및 더 높은 세대의 새 임대 발급이 가능함을 검증하는 회귀 테스트를 추가했다.
- [x] Linux Docker(`python:3.14-slim`, 비루트, `dbus`, `openssl`, `curl`)에서 `uv sync --locked`, `ruff check/format`, `mypy src`, `uv pip check`, `pytest -q` **344개 통과**.
- [x] 별도 검토자의 독립 리뷰에서 차단 결함 없이 `APPROVE`를 받았다(`AlreadyConnected` 로그 가시성, `self.owner` 빈 값 방어, 비-`ConnectProfile` 테스트 보강은 비차단 메모로 유지).
- [ ] 실기기에서 자동 재연결되는 스피커(`B0:AA`)의 재생 시작 및 서비스 재시작 후 복구를 확인한다.

## 업데이트 진행률(`progress`) 보고

- [x] `release.get()`·`download()`에 `on_progress` 콜백을 추가하고, `Updater.install()`(준비 5% → 다운로드 5..70% → 압축 해제 80% → 실행 검증 90% → 전환 준비 95%)·`rollback()`(10% → 95%)에서 진행률을 보고하도록 했다.
- [x] `Maintenance.public()`에 `progress` 필드를 추가했다(`pending`/`installing` 동안 0..95%, 유휴·종료 상태는 `null`). `update.updated` 이벤트는 5% 이상 변화, 95% 도달, 또는 상태 변경 시 발행한다. `tests/fixtures/v1.json`도 함께 갱신했다.
- [x] `tests/test_update.py`에서 `progress` 단조 증가·종료 시 `None`·`v1.json` 계약 일치를 검증하고 `test_every_status_is_announced`를 상태 전이(`groupby`) + 진행률 단언으로 갱신했다.
- [x] Linux Docker(`python:3.14-slim`, 비루트, `dbus`, `openssl`, `curl`)에서 `uv sync --locked`, `ruff check/format`, `mypy src`, `uv pip check`, `pytest -q` **345개 통과**.
- [x] 별도 검토자의 독립 리뷰 1차 지적(`stage()` 후 `report(95)` 오류 격리)을 수정하고, 같은 검토자의 재검토(`22ce43d..57db056`)에서 차단 결함 없이 `APPROVE`를 받았다(이중 `self.latest()` 읽기·`DESIGN.md` 동기화·롤백/중간 실패 세부 테스트는 비차단 메모로 유지).
- [ ] 실기기에서 HA 업데이트 엔티티의 진행률 표시를 확인한다.

## 스피커별 블루투스 연결 유지(`keep_connected`) 및 백그라운드 자동 검색 제거

- [x] 경로별 `keep_connected`(기본 `false`)를 추가하고 `POST /v1/pairings`·`PATCH /v1/speakers/{speaker_id}`에서 검증·저장하도록 했다. `keep_connected: true`인 경우 페어링·자연 종료·`stop`·`DELETE /v1/leases/{lease_id}` 시 MPV 출력과 임대만 해제하고 연결을 유지하며, `disconnect=true`, `cmd="disconnect"`, `cmd="switch_to"`, `keep_connected` 해제, 페어링 취소 시에는 연결을 끊는다. 단일 연결 어댑터에서 새 연결이 `disconnected`로 실패하면 같은 어댑터의 유휴 연결 스피커를 해제한 뒤 1회 재시도한다.
- [x] 백그라운드 자동 검색(`Scans.tick()` 주기 검색)을 제거했다. API v1 호환을 위해 `PUT /v1/discovery`는 유지하되 불리언 검증 후 항상 `{"enabled": false}`를 저장·반환하고 `discovery_enabled`는 항상 `false`로 보고한다.
- [x] Linux Docker(`python:3.14-slim`, 비루트, `dbus-daemon`, `openssl`, `curl`)에서 `ruff check .`, `ruff format --check .`, `mypy src`, `pip check`, `pytest -q` **353개 통과**. `shellcheck install.sh tools/*.sh` 통과.
- [x] 별도 검토자의 독립 리뷰 1차 차단 지적 4건(재연결 실패/취소/어댑터 불가 시 `connection` 정리, `Proxy.edit()` 어댑터 점유 보호, `disconnect` 쿼리 선검증 및 `disconnecting` 해제 누수 제거, 유휴 피어 해제 시간 제한·삭제 경합 방어)을 모두 반영했고 재검토에서 `APPROVE`를 받았다.
- [ ] 실기기에서 유휴 시 절전되는 스피커의 연결 유지, 다른 스피커로 전환 시 단일 연결 어댑터 폴백, `keep_connected` 해제 시 즉시 연결 해제를 확인한다.

## 유휴 스피커의 실제 연결 상태 보고

- [x] `keep_connected`로 연결을 유지하던 스피커의 전원을 꺼도 `connection`이 `connected`로 남던 문제를 고쳤다. 서비스가 임대 중 직접 연결한 결과가 없으면 `BlueZ.linked()`의 신호 캐시로 보고하고, 임대가 없을 때 바뀌면 `speaker.updated`를 발행한다. 연결·해제·재생 판단에 쓰는 내부 기록과 API v1 형식은 바꾸지 않았다.
- [x] Linux Docker(`python:3.14-slim-trixie`, 비루트)에서 `pytest -q` **358개 통과**(네 묶음 병렬), `ruff check`/`format`, `mypy src` 통과.
- [x] 별도 검토자의 독립 리뷰 1차 차단 지적(하나뿐인 어댑터를 뽑으면 `connected`가 남음)과 비차단 4건을 반영했고 재검토에서 `APPROVE`를 받았다. 유지하던 스피커를 끈 뒤 임대를 시작하면 연결을 시도하기 전까지 잠시 `connected`로 보고할 수 있는 점은 비차단 메모로 유지한다.
- [ ] 실기기에서 대기 중 스피커 전원을 끄고 켤 때 상태가 바뀌는지 확인한다.

## 유선 출력 등록

- [x] USB DAC, AUX, HDMI 검색과 명시적 등록, 출력 고정 및 재연결 처리. 독립 리뷰 후 프록시별 식별자 분리, 기존 Bluetooth 자동 활성화, 일시 조회 실패 처리를 보완했다.
- [x] Linux 컨테이너에서 일반 사용자로 패키지 설치 후 pytest 363개 통과. mypy와 Ruff 통과. 모의 그래프에서 중복 이름 거부, 노드 교체와 장치 변경을 시험했다.
- [ ] 실제 USB DAC 분리 및 재연결, AUX와 HDMI 분리 재생, Bluetooth 동시 재생 중 다른 출력으로 소리가 새지 않는지 확인한다.

## 출력별 음질 설정과 진단

- [x] HA 스피커 설정과 진단 센서, 프록시의 A2DP 프로필 선택과 유선 MPV 샘플레이트 요청, 구버전 호환, 한영 사용 설명을 반영했다. 독립 검토에서 발견한 aptX HD와 SBC-XQ 기본 프로필 표시명 매칭을 수정하고 회귀 시험을 추가했다.
- [x] Linux 컨테이너에서 프록시 pytest 366개, HA 테스트 환경에서 pytest 347개 통과. 출력 정보와 프로필 교체는 모의 시험이다.
- [ ] 실제 Bluetooth에서 코덱 전환과 재연결, USB DAC·AUX·HDMI에서 자동 및 지정 샘플레이트의 실제 출력, 재생 안정성과 센서 표시를 대조한다.

### 지원 목록 필터와 비교 센서

- [x] 연결된 경로가 보고한 코덱과 유선 샘플레이트·PCM 조합만 표시한다. 지원 목록이 없을 때 저장값을 보존하고, 재생 시 대상 경로에서 재확인한다. 독립 검토 의견을 반영해 자동만 보이는 경우의 복구 안내를 추가했다.
- [x] 요청값·저장값·관측값과 설정 일치 여부를 표시한다. Linux 컨테이너 프록시 367개, HA 349개 테스트 통과. 모의 프로필과 형식 조합, 지원 목록 소실, 불일치와 일치, 재생 중 설정 변경을 검증했다. 양쪽 Ruff 검사와 프록시 Linux 대상 mypy 통과.
- [ ] 실기기별 PipeWire 보고값 및 실제 출력 대조는 위 실기기 검증에 포함한다.

### 24비트 유선 출력

- [x] 24비트 3바이트와 4바이트 형식 지원, 설정 복원과 센서 비교를 추가했다. 독립 리뷰에 따라 재생 시작 전 중단 시 MPV를 먼저 종료하고 복원 결과를 다시 조회하도록 변경했다. Linux 프록시 371개, HA 351개 테스트 통과.
- [x] 격리한 Debian 컨테이너에서 MPV 0.40.0, PipeWire 1.4.2, WirePlumber 0.5.8로 확인했다. 형식별로 새 세션을 열고 api.alsa.pcm.sink 어댑터에 api.alsa.path="null", node.name=alsa_output.test, audio.rate=48000, audio.channels=2를 지정했다. USB Device 객체와 device.id만 시험용으로 주입했다. Playback에 6초 24비트 무음 WAV를 공급하고 48000/S24LE와 48000/S24_32LE 각각 ready 이후 pw-dump Format 및 output_audio 일치와 Props의 audio.format=UNKNOWN 복원을 확인했다.
- [ ] 물리 USB DAC, AUX, HDMI에서 지원 목록과 실제 출력 확인이 남았다. 가상 시험으로 물리 DAC의 유효 비트 수나 비트 단위 무변환은 확인할 수 없다.

### A2DP Delay Reporting 로컬 진단

- [x] 01f0aad 기반 작업본 · Codex 자체 검토. 읽기 전용이며 출력 제어와 공개 API 변경 없음. BlueZ 모의 신호로 0과 미확인 구분, 중복 제거, 무효화, 최근 16건 제한과 재연결 분리를 확인했다. macOS에서 Linux 전용 검사 실패 후 Linux Docker에서 프로젝트 설치 및 일반 사용자 환경으로 전체 372건 통과. Ruff와 Linux mypy 통과.
- [ ] 실기기에서 재생 전 monitor를 켜고 재생 중 doctor의 a2dp_delay와 대조한다. 스피커별 값 제공 여부와 갱신 빈도는 미확인이다.

### HA 스피커별 지연 진단

- [x] 01f0aad 기반 작업본 · Codex 자체 검토. API v1 스피커 상태의 선택 필드만 추가했다. 주소 끝자리가 같은 기기와 다른 어댑터를 구분하고 지연만 변경된 경우에도 상태를 발행하는지 검사했다. Linux Docker 373건, Ruff, Linux 대상 mypy 통과. 실기기 확인은 남아 있다.

### 연결 유지를 끈 스피커의 자동 연결 해제

- [x] 임대 없이 연결된 조용한 스피커를 끊는다. 소리 판별, 확인 불가 시 유지, 반복 연결 제한, 해제 중 임대 대기를 모의 Bluetooth로 시험했다. f091c13 기반 작업본을 구현에 참여하지 않은 별도 에이전트가 독립 리뷰했다. 같은 어댑터의 두 번째 해제가 기다리던 임대를 거절시키는 문제, 진행 중인 검색 중단, 다른 세션이 쓰는 장치를 조용함으로 보는 문제를 고치고 회귀 시험을 추가했다.
- [ ] 실기기에서 `keep_connected`를 끈 스피커의 전원을 켜 약 10~15초 뒤 끊기는지, 다른 앱 재생 중에는 유지되는지, 끊긴 뒤 HA 재생이 정상인지 확인한다. 해제 응답이 8초를 넘긴 뒤 바로 재생해도 끊기거나 어댑터가 격리되지 않는지도 본다.

### x86_64(amd64) 배포

- [x] e58e57b 기반 작업본 · Claude 자체 검토. 두 아키텍처를 각각 빌드하고 tools/combine.py로 한 릴리스로 묶는다. 서명 검사는 두 파일을 모두 요구하고 베타 설치 스크립트는 아키텍처별 해시를 담는다. Debian trixie 컨테이너, Python 3.14.11에서 ARM64 413건, x86_64(ARM Mac의 에뮬레이션) 413건 통과. 두 환경에서 build-linux.sh와 package_smoke.py, 두 결과의 combine.py와 서명 전 검사 통과. Ruff, mypy src, ShellCheck, actionlint 1.7.12 통과.
- [x] cab4ce1 브랜치 시험 빌드 [52875107989](https://github.com/eigger/bluadio/actions/runs/52875107989)의 ARM64·x86_64 실행기에서 package_smoke.py와 install_smoke.py 통과. 두 파일을 묶은 결과의 체크섬을 확인했다. 서명과 첨부는 실행하지 않았다.
- [x] 구현에 참여하지 않은 별도 에이전트가 cab4ce1를 독립 리뷰했다. 병합을 막을 결함은 없었다. 두 아키텍처의 파일이 뒤바뀌어도 서명하는 문제를 실제 빌드로 재현하고, 서명 전에 프로그램의 CPU 종류를 확인하도록 고쳐 회귀 시험을 추가했다. 수정 후 시험 빌드의 두 파일은 통과하고 뒤바꾼 파일은 거절된다. 이 수정은 자체 검토만 했다.
- [ ] 서명 키를 쓰는 전체 흐름과 0.9.0에서의 실제 업데이트를 다음 릴리스에서 확인한다.
- [ ] x86_64 실기기 또는 USB 동글을 연결한 가상 머신에서 설치, 페어링, 재생, 업데이트, 제거를 확인한다.

## BLE 프록시 선택 기능 구현과 병행 검증

- [x] 현행 코드 확인. Classic 검색은 단일 관찰자와 `bredr` 필터를 사용하며 기존 HA 통합에는 원격 BLE 스캐너 등록이 없다.
- [x] Linux Docker에서 `python -m pytest -q tests/test_bluez.py tests/test_audio.py` 69건 통과. macOS 최초 실행은 Linux boot_id 부재로 19건 실패했다. 현행 오디오 회귀 검사만 해당한다.
- [x] HA 2026.8.0 / habluetooth 6.26.5 및 HA 2026.10.4 / 7.1.2에서 임시 pytest 각 1건 통과. 테스트용 HA Bluetooth 관리자에 비연결 원격 스캐너를 등록하고 `test_play_and_lost_response`의 모의 `play_url` 응답을 보류한 동안 제조사 값 0~999의 광고를 순차 주입했다. 마지막 값 999, 연결 가능 목록 제외, 기존 재생 제어 단언 및 해제를 확인했다. Bluetooth 저장소와 매처는 모의 객체다. 실제 음향·무선·GATT·네트워크는 포함하지 않는다.
- [x] Raspberry Pi 3 Model B Rev 1.2, Linux 6.18.34+rpt-rpi-v8, BlueZ 5.82에서 내장 UART 컨트롤러 하나의 BR/EDR·LE 활성화와 동시 지원 비트를 확인했다.
- [x] 동일 어댑터 단기 실측. BLE 검색 후 이중 모드 스피커 표시 이름이 바뀌어 사용자가 동일 기기임을 확인했다. 승인한 A2DP 프로필에 연결하고 해당 PipeWire 노드 일련번호에만 pw-play로 저음량 440Hz 시험음을 보냈다. 2초 후 BlueZ D-Bus에서 Transport=le, DuplicateData=true로 검색했다. 10.79초간 출력 노드 running 10/10회, 장치 경로 24개에서 RSSI 변경 62건을 관측했다. 광고 원문·누락률, 청감, 장시간 안정성, 실제 Bluadio 경유 재생은 미검증이다.
- [x] 동일 컨트롤러에서 세 기능의 단기 병행 확인. HA 관측값의 connectable=false만으로 기기 연결 가능 여부를 판단하지 않고 실제 주소·제조사 코드와 btmon의 ADV_IND를 확인했다. 위 시험과 같은 재생·검색 중 별도 승인 BLE 기기에 연결했다. 검색 시작 후 12.22초 구간에서 연결 시점과 반복 관측 5회 모두 출력 running, 표준 GATT 특성 읽기 5/5회 성공(각 2바이트), 반복 구간에 RSSI 변경 39건을 관측했다. 종료 후 검색 꺼짐, 연결 0개, 기존 페어링 2개 유지 확인. 쓰기·알림·페어링은 시험하지 않았다.
- [x] 별도 BlueZ 세션(`src/bluadio/ble_bluez.py`)과 광고 전송(`/v1/ble/events`, 분리 큐 256/256) → 승인·원자적 슬롯(1)·GATT 및 범위 제한 Agent(`src/bluadio/ble.py`) → 재시작·유지보수·동글 분리·토큰 폐기·15초 연결 단절 유예·과부하 복구까지 구현했다. `tests/fixtures/v1.json` 계약을 `hass-bluadio`와 바이트 단위로 일치시켰다. DB 스키마를 v5→v6(`ble_config`, `ble_bonds`)로 확장했고 신규·기존 설치 모두 기본 꺼짐이다.
- [x] Linux Docker(`bluadio-check-tmp:latest`, Python 3.14.11, non-root `tester` 사용자)에서 `ruff format --check .`, `ruff check .`, `mypy src`, `python -m pytest -q`를 실행해 425건 전체 통과했다(`tests/test_ble_bluez.py` 실제 사설 `dbus-daemon` 동시 Classic/BLE 필터 병합·Agent·GATT·공유 해제 보호, `tests/test_ble_proxy.py` 승인·슬롯·멱등 쓰기·MTU·타임아웃·bond 보존·과부하·프라이버시·재생 중 켜기/끄기·유예 만료·동글 제거·유지보수 포함).
- [x] ‘Bluetooth 프록시 사용’ 기본 꺼짐, 재생 중 켜기·끄기, 유지보수/동글 분리/토큰 폐기/15초 유예 만료, 기존 출력과 임대 보존을 모의/사설 D-Bus 환경에서 확인했다.
- [x] 설치·옵트인·어댑터 역할·승인·비활성화·복구·업데이트·제거 안내를 `README.md`, `README.ko.md`, `INSTALL.md`, `INSTALL.ko.md`에 반영했다.
- [ ] **조합별 안정성 시험 (미검증)**: 승인된 실기기 환경(SSH 키 없음, 본 작업 범위 외)에서 A2DP 단독 기준선, BLE 단독 기준선, 별도 광고 송신기와 GATT 대상, 허용치, 60분 이상 병행 시험, 2.4GHz Wi-Fi 부하, 실제 음향 및 누락률·최대 공백·GATT 지연 실측이 남아 있다.
- [ ] **독립 리뷰 대기**: 구현에 참여하지 않은 별도 Codex 세션에서 변경분 및 검증 근거를 독립 검토해야 한다.
- [x] **독립 리뷰 결함 수정(PR #40 / #41, R01–R08)**:
  - R01: 동일 `request_id` 동시 GATT 쓰기(`read`/`write`/`notify`/`pair`/`clear_cache`/`connect` 포함)를 `inflight` Future로 합쳐 단일 실행·충돌 시 `409 request_conflict`로 차단했다(`test_r01_concurrent_identical_write_single_execution`).
  - R02: `BleBlueZ`가 `owned_connections`로 직접 연 연결만 해제하며, 사전 연결/동시 `AlreadyConnected`를 `409 busy`로 거절하고 `BleProxy.connect`에서도 외부 연결에 `disconnect`를 호출하지 않도록 고쳤다(`test_r02_and_r03_ownership_and_address_type_validation`, `test_r02_external_connection_busy_does_not_disconnect`).
  - R03: `BleBlueZ.connect`에서 실제 BlueZ `AddressType`을 승인된 `address_type`과 대조해 누락/불일치 시 `403 not_approved`로 `Pair`/`Connect` 전에 차단했다.
  - R05: `enabled=True`로 서비스가 시작되거나 HA 미접속 상태로 설정을 켰을 때도 15초 유예 타이머를 시작해 만료 시 스캔을 중지하고 `refresh_adapters`가 재시작하지 않게 했다(`test_r05_startup_without_ha_expires_scan_grace`).
  - R06: 연결 해제 결과가 `False`이거나 타임아웃/예외로 불명확하면 `quarantined`로 슬롯을 격리해 재사용을 막고, `refresh_adapters`에서 해제 확인 또는 어댑터 제거 시에만 반환하도록 했다(`test_r06_uncertain_disconnect_quarantines_slot`).
  - R07: `services_changed=True` 상태에서 `read`/`write`/`notify`를 `409 gatt_failed`로 차단하고 서비스 재조회/`clear_cache` 이후에만 허용했다(`test_r07_services_changed_blocks_stale_gatt_ops`).
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **431 passed, 0 failed**.
- [x] **2차 독립 리뷰 결함 수정(PR #40, R09–R11)**:
  - R09: `cleanup_all()`/`_cancel_grace()`가 현재 실행 중인 `grace_task` 자신을 취소하지 않도록 수정하고 `_expire()`의 `finally`에서도 현재 태스크 일치 여부를 확인하도록 해 비동기 `stop_scan`과 GATT 연결 정리가 완료되게 했다(`test_r09_grace_expiry_completes_async_stop_scan_and_disconnect`).
  - R10: `BleProxy._connect_valid()`가 승인·역할·`connect_enabled`·유지보수·유예 만료·세대 변경을 모두 검사하고 `BleBackend.connect(..., valid=...)` 호출 전후로 재확인한다. `BleBlueZ.connect()`에서도 `Device1.Connect` 직전(일반 연결 및 페어링 직후)에 `valid()`를 재검사해 무효 상태에서 `Connect` 호출 0회를 보장한다(`test_r10_connect_rechecks_valid_before_device_connect`, `test_r10_bluez_connect_skips_dbus_connect_when_valid_becomes_false`).
  - R11: `BleBlueZ._lookup_device()`와 읽기 전용 `is_connected()`를 추가해 `disconnect()` 중 조회 `Fault`/`TimeoutError` 발생 시 소유권과 격리를 유지하고 `False`를 반환하도록 수정했다. `BleProxy.refresh_adapters()`는 불명확한 `Disconnect`를 반복하지 않고 읽기 전용 `is_connected()`로 해제 확정(`False`) 또는 어댑터 제거 시에만 슬롯을 반환한다(`test_r11_quarantine_uses_readonly_status_without_repeating_disconnect`, `test_r11_bluez_disconnect_lookup_fault_keeps_ownership_and_readonly_check`).
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **436 passed in 25.46s**.
- [x] **3차 독립 리뷰 결함 수정(PR #40, R13–R14)**:
  - R13: 유예 대기 타이머(`grace_task`)와 실제 정리 작업(`cleanup_task`)의 수명주기를 분리했다. `_cancel_grace()`는 대기 타이머만 취소하며, 재접속(`handle_ws`)·설정 변경(`apply_config`)·종료(`stop`)는 `_wait_cleanup()`으로 진행 중인 정리가 끝난 뒤에만 새 세션/스캔을 활성화한다(`test_r13_ws_reconnect_during_grace_cleanup_waits_for_cleanup`).
  - R14: `_close_handle()`이 진행 중인 정리 태스크를 `self.closing`으로 공유하도록 하고, 늦은 `Connect` 응답이 이미 격리되었거나 닫힌 연결에서 도착하면 `Disconnect`를 반복하지 않고 `_check_quarantined_handle()`의 읽기 전용 `is_connected()`로 상태 확인 및 격리 유지/해제만 수행하도록 수정했다(`test_r14_late_connect_after_quarantined_disconnect_does_not_repeat_disconnect`).
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **438 passed in 26.09s**.
- [x] **4차 독립 리뷰 결함 수정(PR #40, R16–R17)**:
  - R16: `closing_adapters`를 추가하고 `_cleanup_adapter()`·`cleanup_all()`이 진행 중인 `closing` 태스크 완료를 기다리도록 수정했다. 슬롯 정리 시 `closing` 및 `quarantined` 핸들을 모두 보존하고, 격리 등록 시 `slots`에도 함께 보장해 결과 불명 후 재활성화해도 신규 슬롯 예약이 `409 slots_exhausted`로 거절되도록 했다(`test_r16_cleanup_all_waits_for_closing_and_preserves_quarantined_slot`).
  - R17: `BleProxy`에 프로세스 `epoch`(기본값 `Control.epoch` 전달)를 추가해 `POST /v1/ble/connections` 응답에 선택 필드 `"epoch"`를 포함시키고 `tests/fixtures/v1.json` 계약을 `hass-bluadio`와 바이트 단위로 동기화했다(`test_r17_connect_response_includes_service_epoch`).
  - Linux Docker 비-root 검증: `cmp -s` fixture 일치, `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **440 passed in 25.80s**.
- [x] **5차 독립 리뷰 결함 수정(PR #40, R18)**:
  - R18: 어댑터별 `scan_locks`, `starting_scans`, `scan_tokens`, `scan_generations`를 추가해 검색 시작/종료 수명주기와 소유권을 직렬화했다. `_start_adapter_scan()`은 `start_scan()` 응답 직후 활성화·유예·유지보수·세대·어댑터 가용성·역할·스캔 모드를 재검증하고, 무효화 시 락 안에서 즉시 `stop_scan()`을 호출하고 `scanning`에 추가하지 않는다. `_stop_adapter_scan()`은 `max_gen`으로 새 세션의 검색을 잘못 종료하지 않게 보호한다. `apply_config()`도 `config_gen`이 바뀌었으면 이전 활성화 작업을 조기 종료한다(`test_r18_start_scan_in_flight_off_stops_and_clears_scanning`, `test_r18_start_scan_in_flight_off_then_on_preserves_new_session_scan`, `test_r18_start_scan_in_flight_adapter_removed_clears_scanning`).
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **443 passed in 25.69s**.
- [x] **6차 독립 리뷰 개선(PR #40, R19)**:
  - R19: `BleBlueZ`와 `BleProxy`에 검색 결과 불명 상태(`scan_uncertain`)와 읽기 전용 `is_discovering()`을 추가했다. `StartDiscovery` 응답 유실(`TimeoutError`/`CancelledError`) 또는 `StopDiscovery` 시간 초과·실패 시 불명 상태로 기록해 `StartDiscovery` 반복을 차단하고(`outcome_unknown`), 서비스가 소유하거나 불명 상태인 BLE 세션에 한해 옵션 OFF 시 `StopDiscovery`로 정리한다(외부 앱·Classic 오디오 검색은 0회 호출). `"No discovery started"` 응답 및 읽기 전용 `Discovering=False` 관측 시 복구되며 BlueZ 재시작·버스 재연결 시 상태를 초기화한다(`test_r19_bluez_scan_uncertain_start_stop_and_external_protection`, `test_r19_proxy_scan_start_timeout_off_and_recovery`, `test_r19_proxy_scan_stop_timeout_blocks_restart_until_recovered`).
  - `hass-bluadio` PR #41은 사용자 승인에 따라 squash 병합(`09e1c73835d7507320592f1b6e25e4fc85206d3c`)했다.
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **446 passed in 25.62s**.
- [x] **7차 독립 리뷰 개선(PR #40, R20)**:
  - R20: `BleBackend.scan_session() -> int`를 추가하고 `BleBlueZ`가 `NameOwnerChanged`(BlueZ 재시작) 및 D-Bus 버스 재연결 시 `_session_id`를 증가시키도록 수정했다. BlueZ owner 변경 시 기존 GATT 연결·슬롯을 정리하고, 같은 owner의 D-Bus 재연결 시에는 `adapters()`에서 `Connected=True`인 연결만 유지하고 끊어진 연결만 정리한다. `BleProxy`는 `_sync_backend_session()`·`scan_backend_sessions`로 양쪽 상태를 동기화해 활성 어댑터 검색을 정확히 한 번 복구하고 OFF 상태에서는 시작하지 않으며, 세션 불일치 시 `state()`가 `scan_mode="none"`을 반환한다(`test_r20_bluez_restart_and_dbus_reconnect_recover_scan_and_connections`, `test_r20_proxy_resyncs_scan_on_backend_session_change_and_respects_off`).
  - Linux Docker 비-root 검증: `ruff format --check .`, `ruff check .`, `mypy src`, `pytest -q` **448 passed in 25.45s**.
- [x] **일괄 리뷰 후속 수정(PR #40/#41 병합 이후 별도 PR, 항목 1·2·3·5)**:
  - 항목 1(관리자 세션과 BLE 수명주기): `Control`이 `has_session`을 `BleProxy`에 전달하고 `enroll()` 시 `on_session_change(authorized=True)`로 이전 BLE WS·스캔·연결을 즉시 무효화·종료한다. `handle_ws()`는 `ws.prepare()`·`_wait_cleanup()` 직후와 `self.clients` 등록 직전에 `authorized`와 `_session_active()`를 재검사한다. `revoke()`와 무세션 재시작 상태에서 `refresh_adapters()`/`_reconcile_scans()`가 검색을 재개하지 않으며 `INSTALL.md`/`INSTALL.ko.md` 설명을 실제 `end_session` 동작에 맞췄다.
  - 항목 2(GATT 연결 성립·요청 ID 정리·`inflight` 보장): `BleBlueZ.connect()`에 단일 전체 `deadline`을 적용하고 `ServicesResolved` 미완료 시 `TimeoutError`로 실패하도록 수정했다. `BleProxy.connect()`는 `services_resolved=True`를 필수 확인하고, 미소유 연결 정리용 `unclaimed_ttl_s`(기본 15초) 및 `GET/DELETE /v1/ble/requests/{request_id}`(사전 취소·진행 중 취소·응답 유실 핸들 정리, 격리 핸들 반복 `Disconnect` 방지)를 추가했다. `connect`/`read`/`write`/`notify`/`pair`/`unpair`/`clear_cache` 모두 `TimeoutError`/예상 밖 예외 및 `finally`에서 `inflight`를 정리해 대기자를 깨운다.
  - 항목 3(BLE 광고 출처 판별): `_extract_ad()`가 `AddressType="public"`만으로 Classic 오디오 기기를 BLE로 분류하지 않도록 BR/EDR UUID·`Class` 판별을 추가하고, `_on_device_update()`에서 이중 모드 기기의 비-LE 갱신 및 LE 기기의 변경 없는 `Name`/`Alias`/`UUIDs` 재발행을 차단했다.
  - 항목 5(이벤트 전달 및 태스크 정리): `asyncio.Queue` 두 개와 `FIRST_COMPLETED` 대기 태스크를 `deque` + `asyncio.Event` + 제자리 병합 `ble.dropped` + 연결별 연속 단조 `wire_seq`로 교체해 유휴 WS 종료 시 미회수 대기 태스크 0건, 제어·알림 FIFO 우선 전달 및 허위 순번 누락 방지를 확보했다.
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`) 검증: `ruff check .` 통과, `ruff format --check .`(69개 파일) 통과, `mypy src`(23개 소스 파일) 통과, `pytest -q` **454 passed** + console-script shim(`bluadio`)으로 `tests/test_runtime.py` **3 passed** (**455 passed, 0 failed**). `tests/fixtures/v1.json`은 `hass-bluadio`와 바이트 단위 일치(`cmp -s`). `check_service.py`/`check_session.py`는 작업 공간에 없어 미실행, `shellcheck`와 `pip`은 해당 Docker 이미지에 없어 CI 확인 대상이다.
  - 미검증 범위: 실제 BlueZ 재시작, 장시간(60분+) 오디오+BLE 공존, 실기기 GATT 쓰기·알림·페어링은 모의/사설 D-Bus 검증과 구분하며 미검증으로 유지한다.
- [x] **독립 종합 리뷰 P1 차단 결함 수정(PR #41, P1-01~P1-05 + P2/P3)**:
  - P1-01: `apply_config()`가 첫 `await` 전에 권한이 사라진 핸들에 `revoked=True`를 동기 기록하고 닫으며, `_get_handle()`이 현재 승인·역할·연결 허용·세션·세대를 공통 재검사(`services`/`read`/`write`/`notify`/`pair`/`unpair`/`clear_cache`).
  - P1-02: `BleBackend.is_paired()`를 삼상태(`True`/`False`/`None`)로 변경하고, `BleBlueZ.connect()`의 `bond_created` 및 `BleBlueZ.pair()` 반환값이 `True`일 때만 소유권을 기록하며 `RemoveDevice` 직전에 이중 모드·외부 연결·페어링 상태를 재검사하고 외부 해제 신호(`on_bond_lost`)로 낡은 `ble_bonds`를 정리한다.
  - P1-03: `Connect` 시간 초과·취소 시 `pending_connects` 및 `uncertain_connect` 격리를 유지해 단일 초기 `Connected=False` 관측으로 슬롯을 반환하지 않고 늦은 `Connected=True` 관측·정산 창(`connect_settle_s`)·BlueZ 재시작(`bluez_generation`)으로만 해제한다.
  - P1-04: 변경 작업(`write`/`pair`/`unpair`/`notify`)의 중복 방지 기록을 핸들별 `mutating_requests`(상한 도달 시 기존 기록 보존 및 `stale_handle` 거절)로 분리해 일반 읽기 캐시 초과로 결과 불명 쓰기가 재실행되지 않도록 수정했다.
  - P1-05: 재등록 직후 `awaiting_resync=True`로 유지해 HA의 `/v1/ble/events` 또는 `PUT /v1/ble/config` 확인 전까지 자동 재검색을 막는다.
  - P2: 광고 큐 대기 시간을 `observed_age_ms`에 전송 시점 기준으로 반영, 예기치 않은 연결 해제 시 `notify_*` 추적 정리, `Proxy.refresh()`의 `on_adapters` 호출에 5초 타임아웃 격리 적용.
  - P3: `TASKS.md`의 중첩 체크박스 정리.
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`, `bluadio` console-script shim) 검증: `ruff check .`, `ruff format --check .`(69개 파일), `mypy src`(23개 파일), `pytest -q` **461 passed in 27.40s**.
- [x] **2차 독립 리뷰 P1 차단 결함 수정(PR #41, R21~R24)**:
  - R21: `BleProxy.connect()`가 `connect_in_flight`를 추적하고 `_close_handle()` 자체가 진행 중 `Connect`를 판별해 승인 철회·비활성화·유지보수·세션 종료·정리 모든 경로에 동일 격리 규칙을 적용한다. `BleBlueZ.disconnect()`/`is_connected()`는 `self._connecting`을 `pending_connects`와 동등하게 취급하며, `Connect` 반환 직후 `valid()`가 `False`여도 소유권과 `pending_connects`를 유지해 늦게 성립한 연결이 추적에서 사라지지 않도록 했다. `connect_returned=True`로 정상 반환된 경우에만 미수령 격리의 `pending_connect` 플래그를 해제해 R14 정리를 유지했다(`test_r21_approval_revoked_during_inflight_connect_keeps_quarantine`).
  - R22: `BleBackend.unpair()`와 `BleBlueZ.unpair()`에 선택적 `valid` 콜백을 추가하고, `BleBlueZ.unpair()`의 `_find_device` 대기 직후 `RemoveDevice` 호출 직전에 `valid()`를 동기 재검사한다. `BleProxy.pair(action="unpair")`는 승인·핸들·세대·세션·`awaiting_resync`·`is_route_device`·`has_ble_bond`를 함께 검사하는 콜백을 전달한다(`test_r22_approval_revoked_during_unpair_lookup_blocks_remove_device`).
  - R23: `BleProxy.__init__`에서 저장된 `enabled=True`인 경우에도 `awaiting_resync=True`로 시작하고, `awaiting_resync` 동안 `state()`의 `ble_enabled`/`connectable`은 `False`, `slots_free`는 `0`으로 보수적으로 표시하며 `connect()` 진입과 `_connect_valid()`, `_get_handle()`을 모두 차단한다(`test_r23_connect_and_state_blocked_while_awaiting_resync`).
  - R24: `_begin_idempotent()`가 단일 저장소가 아닌 전체 저장소(활성 `mutating_requests`, `closed_mutating_requests`, 일반 `requests`)를 조회해 교차 작업·핸들 `request_id` 재사용을 `request_conflict`로 거절하고, `_find_request_record()`가 변경 작업 기록을 우선 조회하며, 핸들 종료와 완료가 경합해도 `_record_result()`/`_archive_handle_mutations()`로 기록을 보존한다(`test_r24_cross_store_request_id_conflict_and_close_race`).
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`, `bluadio` console-script shim) 검증: `ruff check .`, `ruff format --check .`(69개 파일), `mypy src`(23개 파일), `pytest -q` **465 passed in 27.00s**. 실기기·장시간 공존·실제 BlueZ 재시작은 여전히 미검증 범위다.
- [x] **3차 독립 리뷰 P1 차단 결함 및 R28 수정(PR #41, R26~R28)**:
  - R26: `apply_config()`가 `self.enabled`/`self.config`/`self.awaiting_resync`를 변경하기 전에 `store.save_ble_config()`를 먼저 수행한다. `sqlite3.Error`/`OSError` 실패 시 활성화·권한 확대·`awaiting_resync` 해제는 하지 않고, 비활성화·승인 축소 요청은 fail-closed 교집합(`_intersect_config()`)으로 메모리에서도 즉시 차단·정리한다. `Fault`에 선택적 `retryable`/`recovery` 필드를 추가해 API가 HTTP 503(`storage_error`, `retryable=True`, 복구 안내)을 반환한다(`test_r26_config_save_failure_preserves_db_and_fails_closed`).
  - R27: `Control.ble_http()`가 `authorized=lambda: self.authorized(r)` 콜백을 `apply_config()`에 전달하고, `apply_config()`가 `_wait_cleanup()` 대기 종료 직후 영구 저장·메모리 변경 전에 동기 재검사해 토큰 교체·폐기 이후 대기 중이던 요청을 HTTP 401(`unauthorized`)로 거절한다(`test_r27_config_put_blocked_when_token_rotated_or_revoked_during_cleanup`).
  - R28: `BleProxy.connect()`의 `except Fault` 처리에서 `outcome_unknown`/`timeout`을 제외한 명확한 거절(`gatt_failed` 등)은 `connect_in_flight=False`로 정리해 `Connected=False`이고 `pending_connects`가 없는 경우 35초 격리 없이 슬롯을 즉시 반환한다(`test_r28_explicit_gatt_failed_releases_slot_without_quarantine`).
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`, `bluadio` console-script shim) 검증: `ruff check .`, `ruff format --check .`(69개 파일), `mypy src`(23개 파일), `pytest -q` **468 passed in 26.42s**, `v1.json` 바이트 일치(`cmp -s`). `hass-bluadio`는 변경하지 않았다. 실기기·장시간 공존·실제 BlueZ 재시작은 여전히 미검증 범위다.
- [x] **4차 독립 리뷰 P1 차단 결함 수정(PR #41, R29)**:
  - R29: `_intersect_config()`의 역할 계산을 명시적 `(audio_allowed, ble_allowed)` 2비트 교집합(`_ROLE_CAPS`/`_CAPS_ROLE`/`_intersect_role()`)으로 교체해 `disabled`, `audio_only`, `ble_only`, `dual`의 모든 16개 전환 조합과 누락 어댑터에서 저장 실패 시 권한이 확대되지 않고 비활성화가 즉시 적용되도록 수정했다. BLE가 허용되지 않으면 `connect_enabled=False`, `approved_devices=[]`로 정리하고 기존 핸들·검색·신규 연결을 모두 차단한다(`test_r29_intersect_config_all_role_transitions_and_disabled_save_failure`).
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`, `bluadio` console-script shim) 검증: `ruff check .`, `ruff format --check .`(69개 파일), `mypy src`(23개 파일), `pytest -q` **469 passed in 26.61s**, `v1.json` 바이트 일치(`cmp -s`). `hass-bluadio`는 변경하지 않았다(R30은 후속 개선으로 유지). 실기기·장시간 공존·실제 BlueZ 재시작은 여전히 미검증 범위다.
- [x] **5차 독립 리뷰 P1 차단 결함 수정(PR #41, R31)**:
  - R31: `Scans.available()`에 `audio_allowed` 실시간 필터를 연결하고, `Proxy.sync_ble_roles()`를 추가해 `PUT /v1/ble/config`가 성공·실패(`Fault`) 어느 경로로 종료되든 축소된 BLE 역할을 `scans.adapters`·Classic 검색 중지·`adapter.updated`에 즉시 반영한다. `Proxy.off()`에서도 `ble_audio_allowed()`가 `False`인 어댑터를 제외해 자동 전원 켜기를 방지했다. BLE 전체 끄기(`enabled=False`) 시에는 `audio_allowed()`가 `True`로 유지돼 기존·신규 오디오 동작을 보존한다(`test_r31_disabled_role_save_failure_blocks_classic_scan_and_new_audio_lease_immediately`).
  - Linux Docker 비-root(`bluadio-check-tmp:latest`, Python 3.14.11, `nobody`, `bluadio` console-script shim) 검증: `ruff check .`, `ruff format --check .`(69개 파일), `mypy src`(23개 파일), `pytest -q` **470 passed in 27.74s**, `v1.json` 바이트 일치(`cmp -s`). `hass-bluadio`는 변경하지 않았다(R30은 후속 개선으로 유지). 실기기·장시간 공존·실제 BlueZ 재시작은 여전히 미검증 범위다.

### BLE 프록시 설정 및 어댑터 표시 변경

- [x] 주소 입력 없이 전체 연결을 허용하는 옵션, 1~8개 슬롯(기본 1), 자동·활성·수동 스캔 및 짧은 HA 어댑터 식별자를 양쪽 프로젝트에 반영했다. 기존 설정을 읽을 때 주소 제한을 자동으로 풀지 않는다.
- [x] 독립 검토에서 발견한 동일 대상 중복 연결, 자동 모드 전환 시 스캐너 재등록, 오프라인 기존 항목 보존, 최초 수동 검색 지원 확인과 구버전 안내를 수정했다. 수정 후 자체 검토와 회귀 시험을 수행했다.
- [x] HA 2026.8.0 및 2026.10.4에서 각각 `python -m pytest -q tests/components/bluadio` 447건 통과. Linux 컨테이너에서 서비스 wheel을 설치하고 일반 사용자로 `python -m pytest -p no:cacheprovider -q` 472건 통과. 양쪽 변경 Python 파일 Ruff 검사와 포맷 검사, 서비스 `mypy --platform linux src` 통과.
- [ ] 실기기에서 BlueZ 수동 광고 수신, 자동 전환, 복수 GATT 연결과 A2DP 동시 재생 안정성 및 실제 HA 화면 표시를 확인한다.

## Bluetooth 장치 확장 (D1–D9, 계획)

[설계](DESIGN.md)의 D1–D9와 [상대 작업표](../hass-bluadio/TASKS.md)의 같은 번호를 함께 진행한다. D1에서 계약을 먼저 맞추고 각 단계의 양쪽 구현 후 공동 검증한다. D9는 장치별 동의와 요청별 일시정지 확인을 요구한다.

- [ ] **S-D1 등록과 계약** — 일반 후보 검색, 페어링 취소, 공유 프로필 잠금, API와 이벤트 스트림을 구현한다. 공동 시험(H-D1) — 현재 서비스와 통합의 연동, 중복 등록, 재시작, 미확인 요청, 공유 연결 보호와 양쪽 v1 fixture 일치.
- [ ] **S-D2 배터리** — Battery1 수명과 변경을 구독한다. 공동 시험(H-D2) — 0%, 100%, 미지원, 연결 해제·복구, 추가 연결 없음.
- [ ] **S-D3 AVRCP** — MPRIS 발신 경로 판별과 미디어 키 중복 방지를 검증하고 이벤트를 제공한다. 공동 시험(H-D3) — 두 스피커, 발신 불명, HID 중복, 이벤트 전용과 단일 실행, 버튼 기능 해제 후 스피커 절전 복귀.
- [ ] **S-D4 볼륨** — 절대 볼륨 관측과 선택 쓰기를 분리하고 MPV 이득을 보호한다. 공동 시험(H-D4) — 미지원 장치, 반향, 음소거, 경로 전환 시 음량 급변 방지.
- [ ] **S-D5 HID** — evdev 노드 검증과 입력 필터, 최소 권한 설치·회수를 구현한다. 공동 시험(H-D5) — Classic·BLE 키보드, 마우스 휠, 게임패드, 노드 교체, 미승인 입력 차단.
- [ ] **S-D6 버튼 학습** — 단일 입력 학습과 시간 판정, 취소·만료를 구현한다. 공동 시험(H-D6) — 짧게·길게·두 번 누르기, 끊김, 삭제 후 재전송과 입력 기록 없음.
- [ ] **S-D7 마이크** — HFP/HSP 소스 고정, 세션 인증, PCM 전송과 강제 종료를 구현한다. 공동 시험(H-D7) — 별도 출력, 640바이트 프레임, 무단 구독, 음소거, 30초 제한, 단절 시 즉시 해제.
- [ ] **S-D8 Assist** — 입력 종료와 응답 재생 사이의 자원 반환을 검증한다. 공동 시험(H-D8) — 실제 음성 명령과 응답, 인식 오류, 버튼 해제, 언로드 및 원음 미보존.
- [ ] **S-D9 공존과 복구** — 동일 헤드셋 프로필 전환과 원래 링크 복구를 구현한다. 공동 시험(H-D9) — A2DP·HID·BLE 병행, HFP 전환 실패, 프록시 재시작, 다른 출력 유출 및 임의 재개 없음.
- [ ] 단계별로 자동 시험과 실기기 결과를 구분해 양쪽 SHA, 버전, 장치·어댑터 조합, 재현 절차와 미검증 범위를 기록한다. 기존 재생·BLE 회귀와 인증·권한·소유권·출력 격리 변경의 독립 리뷰를 마친다.
- [ ] 출시 전 한·영 설치 및 사용 문서에 지원 조건, 기본값, 첫 설정, 오류 복구, 업데이트·비활성화·제거와 기존 페어링 보존 절차를 반영한다. 진단 자료에서 개인 식별값·PIN·입력 내용·음성을 제외한다.

### S-D1 · S-D2 진행 기록 (PR 1, 독립 리뷰 `APPROVE` · 실기기/H-D1·H-D2 미완료)

- 브랜치 `feat/bluetooth-devices-d1-d2` (기준 `bc88828`). 구현: Gemini. 독립 리뷰: 구현에 참여하지 않은 별도 읽기 전용 검토자(`research` 서브에이전트)가 1차 `REQUEST_CHANGES`(P1 6건, P2 8건, P3 6건) → 2차 `REQUEST_CHANGES`(P1 2건, P3 1건) → 3차 최종 확인 **`APPROVE`** 판정.
- 변경 범위: DB 스키마 v6 → v7(테이블 추가 전용: `devices`, `device_removed`, `device_requests`), `DeviceBackend` 프로토콜([runtime.py](src/bluadio/runtime.py), [cli.py](src/bluadio/cli.py)), BlueZ `Battery1` 구독·일반 장치 작업([bluez.py](src/bluadio/bluez.py)), 수동 배터리 추적([battery.py](src/bluadio/battery.py)), 장치 등록·공유 소유권·재연결 정책·WSS 이벤트([devices.py](src/bluadio/devices.py)), 스캔/프록시/BLE/로컬/API 연동([scans.py](src/bluadio/scans.py), [proxy.py](src/bluadio/proxy.py), [ble.py](src/bluadio/ble.py), [local.py](src/bluadio/local.py), [api.py](src/bluadio/api.py)), `tests/fixtures/v1.json`의 `devices` 섹션 추가 및 런타임 키 동기화, `tests/test_devices.py` 및 `tests/test_devices_bluez.py` 추가.
- 독립 리뷰 주요 수정:
  - **P1-1**: 다중 프로필 공유 링크에서 `DisconnectProfile(SINK)` 성공 시 `last_shared_profile_released`를 기록해 `Proxy.drain()`이 전체 `Disconnect` 없이 임대를 `released`로 정리하도록 수정.
  - **P1-2**: `register()`/`_register_task()`의 어댑터 점유(`audio_busy`) 확인 및 `yield_scan`(`pause` 포함) 추가, `Proxy.device_busy` 연동(`Proxy.acquire()` 포함), `BlueZ.remove()`/`Proxy.pair_task()`/`Proxy.delete()`의 `bond_shared`·`can_remove` 재검사, `pair_device()`/`request()` 정리 시 외부 소유자만 확인하는 `can_remove` 전달, `_external_link_users`/`_external_bond_users`에 `operations`·`local`·`quiet`·`BleProxy.quarantined` 반영.
  - **P1-3**: `on_session_change()`에서 `_op_tasks`까지 취소하고 세션 철회 시 `explicit_hold` 해제, `api.py`의 모든 `await` 뒤 `authorized()` 재검사.
  - **P1-4**: `connect`/`disconnect`의 동시 동일 `request_id` 병합(`_inflight`, 예외 회수 콜백 포함), 재시작 후 `unknown` 요청에 `409 outcome_unknown` 반환, `disconnect()` 예외/취소 시 `uncertain_disconnect`·요청 상태 마감, `BlueZ` 어댑터 누락 시 `KeyError` 대신 `Fault("adapter_unavailable")`.
  - **P1-5**: 무세션 상태 `tick()` 중단, `deferred_busy` 복귀 시 `next_attempt_at` 백오프 보존.
  - **P1-6**: `BatteryMonitor.observe()`가 미연결/미등록 상태에서 `connection_epoch`를 자동 생성하지 않도록 수정, `BlueZ` `InterfacesRemoved(Battery1)` 및 `Connected=False` 시 tombstone 기록으로 스냅샷 역전·동일 퍼센트 재연결 누락 방지, 버스 재연결 시 `bluez_restarted` 발행 보존.
  - **P2/P3**: `v1.json` 전체 payload·오류 `recovery` 동기화, 삭제된 `speaker_id`로 인한 영구 `shared_preserved` 해소, `["audio_output", "battery"]` 결합 시 `use_speaker_lease` 거부, 동시 스캔 `include_all` 승격, DB 선기록 및 `503 storage_error` 일관화, 재연결 취소 대기, 동일 리비전 no-op `request_id` 기록, `pair_device` 타임아웃 어댑터 격리, `Local.remove()` 보호, 교차 테이블 `request_id` 충돌 검사.
- 최종 검증 결과 (`bluadio-check-tmp:latest`, Python 3.14.11, non-root `nobody`, `bluadio` shim):
  - `ruff format --check .`: **73 files already formatted**
  - `ruff check .`: **All checks passed**
  - `mypy --platform linux src`: **Success: no issues found in 25 source files**
  - `pytest -p no:cacheprovider -q`: **490 passed in 29.82s** (0 failed; `test_devices.py`·`test_devices_bluez.py` 18개 + `update.fit()` v7→v6 다운그레이드 포함)
- 외부 PR #47 리뷰(기준 `692fe89`) 수정:
  - **P1**: `disconnect()`/`connect()`/`delete()`에서 `_cancel_reconnect_and_wait()` 호출 전에 `self._op_tasks[device_id]`를 선점하고 `finally`에서 해제하며 `_reconnect_attempt.valid()`에도 `device_id not in self._op_tasks`를 추가해 취소 대기 중 `tick()`의 재연결 재시도를 차단(`test_disconnect_blocks_tick_reconnect_during_cancel_wait`).
  - **P2**: `_DeviceRecord.state_seq` 및 `BlueZ._device_seqs`를 추가해 `inspect_device()`/`adapters()`/`sync()` 대기 중 라이브 상태 신호가 도착한 경우 오래된 스냅샷의 `connected=True` 덮어쓰기를 폐기(`test_sync_discards_stale_snapshot_after_live_disconnect`).
- 미검증 범위: `hass-bluadio` `H-D1`·`H-D2` 연동 및 양쪽 `v1.json` 동기화, 실제 BlueZ·실기기 동작.

### S-D3 · S-D4 진행 기록 (PR 2, 독립 리뷰 `APPROVE` · 실기기/H-D3·H-D4 미완료)

- 브랜치 `feat/bluetooth-avrcp-d3-d4` (기준 `692fe89`, `feat/bluetooth-devices-d1-d2` 위 스택 PR). 구현: Gemini. 독립 리뷰: 구현에 참여하지 않은 별도 읽기 전용 검토자(`research` 서브에이전트)가 1차 `REQUEST_CHANGES`(P1 3건, P2 5건, P3 5건) → 2차 최종 확인 **`APPROVE`** 판정.
- 변경 범위: AVRCP 명령 발신 판정·`MediaTransport1.Volume` 상태 머신([avrcp.py](src/bluadio/avrcp.py)), `DeviceBackend` 확장([runtime.py](src/bluadio/runtime.py)), `Media1.RegisterPlayer`/`UnregisterPlayer`·MPRIS `Properties`·`Volume` 신호 및 tombstone([bluez.py](src/bluadio/bluez.py)), 어댑터별 참조 카운트·이벤트·`media_input_source` 연동([devices.py](src/bluadio/devices.py), [scans.py](src/bluadio/scans.py), [api.py](src/bluadio/api.py)), `tests/fixtures/v1.json` 동기화, `tests/test_avrcp.py` 및 `tests/test_avrcp_bluez.py` 추가. 장치 음량 쓰기는 아래 PR #53에서 추가했다.
- 독립 리뷰 주요 수정:
  - **P1 #1**: `BlueZ.avrcp_uncertain`·`DeviceManager._avrcp_dirty`를 `RegisterPlayer` 대기 전에 기록하고, BlueZ `owner` 변경 가드 및 취소/타임아웃 후 `UnregisterPlayer` 재시도를 보장해 `/org/bluadio/mpris` 잔류(절전 방해) 차단.
  - **P1 #2**: 볼륨 전용 쓰기 뒤 물리 음소거 변경 및 음소거 전용 쓰기 뒤 물리 볼륨 변경을 반향으로 삼키지 않도록 분기 분리, 전송 무효화 시 `pending_echo`/`target_*` 초기화.
  - **P1 #3**: 미추적 전송의 `InterfacesRemoved(MEDIA)`에서도 tombstone을 기록해 진행 중 스냅샷 부활 차단.
  - **P2/P3**: 다중 전송 활성·최신 `seq` 우선 선택 및 `InterfacesRemoved(DEVICE)` 볼륨 정리, 비정상/범위 초과 `Volume` 무시, 등록/연결 시 초기 볼륨 스냅샷 조회 및 `capabilities_changed` 발행, `v1.json` `unsupported_feature` 문구 동기화, `MPRIS` 비활성 시 호출 거절 및 `Properties` `Get`/`GetAll` 응답, `quantize_volume()` 비유한값 거절.
- 최종 검증 결과 (`bluadio-check-tmp:latest`, Python 3.14.11, non-root `nobody`, `bluadio` shim):
  - `ruff format --check .`: **76 files already formatted**
  - `ruff check .`: **All checks passed**
  - `mypy --platform linux src`: **Success: no issues found in 26 source files**
  - `pytest -p no:cacheprovider -q`: **492 passed in 30.13s** (0 failed)
- 미검증 범위(비차단 메모 포함): 실제 BlueZ에서의 `session_player_conflict` 판별과 실제 `Media1` 지원 여부에 따른 `capabilities` 게이팅, `hass-bluadio` `H-D3`·`H-D4` 연동 및 `v1.json` 동기화, 실기기 AVRCP·절전·절대 볼륨 동작.

### S-D5 · S-D6 진행 기록 (PR 3, 독립 리뷰 `APPROVE` · 실기기/H-D5·H-D6 미완료)

- 브랜치 `feat/bluetooth-hid-d5-d6` (기준 `main` `9190224`). 구현: Gemini. 독립 리뷰: 구현에 참여하지 않은 별도 읽기 전용 검토자(`research` 서브에이전트)가 1차 `REQUEST_CHANGES`(P1 2건, P2 7건, P3 4건) → 2차 `REQUEST_CHANGES`(P2 1건) → 3차 최종 확인 **`APPROVE`** 판정.
- 변경 범위: Linux evdev sysfs 검증·노드 재사용 차단·비독점 리더([hid_evdev.py](src/bluadio/hid_evdev.py)), 허용 제어/축 필터·단조 시계 제스처(`short_press`/`long_press`/`double_press`)·단일 입력 학습([hid.py](src/bluadio/hid.py)), `HidBackend` 프로토콜 및 `on_pin`([runtime.py](src/bluadio/runtime.py)), 범위 한정 `DisplayOnly` PIN Agent 및 어댑터 주소 캐시([bluez.py](src/bluadio/bluez.py)), `hid_input` 후보 감지·공유 링크 보호·요청자 한정 `hid.learned`·임시 메모리 PIN·학습 API([scans.py](src/bluadio/scans.py), [devices.py](src/bluadio/devices.py), [api.py](src/bluadio/api.py), [cli.py](src/bluadio/cli.py)), `tests/fixtures/v1.json` 동기화, `tests/test_hid_evdev.py` 및 `tests/test_hid.py` 추가, `tests/test_devices.py` 미지원 기능 검증 갱신. DB 스키마는 `user_version=7` 유지(`gesture_controls`는 `devices.body` JSON에 저장).
- 독립 리뷰 주요 수정:
  - **P1 #1**: `_pair_with_pin_agent()`의 `RegisterAgent`(5초)·`CancelPairing`(1초)·취소 후 대기(1초) 타임아웃 제한, `self.owner` 대조, `call_pair()` 내부 중복 `wait_for` 제거 및 `self.device()` 상태 확인 후에만 `TimeoutError`(어댑터 격리)로 승격, `finally`에서 `pair_task` 취소.
  - **P1 #2**: `_cancelled_jobs`로 취소 직후 `_ephemeral_pins` 즉시 폐기 및 지연 `DisplayPasskey`/`DisplayPinCode` 재기록 차단, `"pin"` 응답에 `Cache-Control: no-store` 헤더 부여.
  - **P2/P3**: `AlreadyExists` 반환 시 기존 bond 소유권 미주장(`False`), `_schedule_wake()` 자기 취소 방지 및 `cancel_learn()` 재스케줄, 제스처 중복 `value=1` 무시 및 학습 직후 `value=0` 릴리스 억제, `device_changed`의 `hid_input` 유지, `DisplayPasskey`/`DisplayPinCode` 엄격 검증, `read_now()` 읽기 전 sysfs 재검증 및 `rescan()` 리더 재부착·2.0초 주기 제한, 다중 노드 보조 `permission_denied` 노출 및 headless `setfacl` 안내, `on_session_change()` 정리 순서, `v1.json` `profiles.hid_input` 및 `DELETE /v1/devices/{device_id}/learn` 동기화.
- PR 49 후속 검토에서 게임패드로 확인된 노드만 절대축을 전달하도록 제한했다. 학습한 키는 해제까지 반복 입력을 차단한다. 마지막 입력 노드가 사라지거나 같은 스캔에서 교체되면 학습과 제스처를 초기화한다. 모의 BlueZ는 PIN 교환이 끝난 뒤 페어링 결과를 반환하도록 수정했다.
- 최종 검증 결과 (`bluadio-check-tmp:latest`, Python 3.14.11, non-root `nobody`, `bluadio` shim):
  - `ruff format --check .`: **80 files already formatted**
  - `ruff check .`: **All checks passed**
  - `mypy --platform linux src`: **Success: no issues found in 28 source files**
  - `pytest -p no:cacheprovider -q`: **506 passed in 33.47s** (0 failed)
- 미검증 범위: 실제 Linux 커널/BlueZ 환경의 Classic HID·BLE HOGP evdev 노드, headless `setfacl` 실기기 설정·회수 절차, 32비트 `armhf` `time_t` 레이아웃, `hass-bluadio` `H-D5`·`H-D6` 연동 및 `v1.json` 동기화.

### S-D7 · S-D8 진행 기록 (PR 4, 독립 리뷰 `APPROVE` · 실기기/H-D7·H-D8 미완료)

- 브랜치 `feat/bluetooth-audio-input-d7-d8` (PR #49 병합 후 `main` `1ec4d8b`에 리베이스). 구현: Gemini. 독립 리뷰: 구현에 참여하지 않은 별도 읽기 전용 검토자(`research` 서브에이전트)가 1차 `REQUEST_CHANGES`(P1 1건, P2 6건, P3 다수) → 2차 최종 확인 **`APPROVE`** 판정.
- 변경 범위: PipeWire HFP/HSP 소스 해석·링크 격리([graph.py](src/bluadio/graph.py)), `pw-cat` 기반 격리 캡처 및 정확한 640B(20ms 16kHz S16LE mono) 프레이밍([audio_capture.py](src/bluadio/audio_capture.py)), 단일 소유자 메모리 세션·`X-Bluadio-Stream-Token`·즉시 자원 해제([audio_input.py](src/bluadio/audio_input.py)), `CaptureStream`/`AudioCaptureBackend`([runtime.py](src/bluadio/runtime.py)), HFP/HSP 게이트웨이 확인([bluez.py](src/bluadio/bluez.py)), 후보 감지·공유 소유권·API 연동([scans.py](src/bluadio/scans.py), [devices.py](src/bluadio/devices.py), [api.py](src/bluadio/api.py), [cli.py](src/bluadio/cli.py)), `tests/fixtures/v1.json` 동기화, `tests/test_audio_input.py` 추가, `tests/test_devices.py` 미지원 기능 검증 갱신. PIN 교환 테스트는 PR #49의 수정본을 유지했다. 동일 헤드셋 전환은 PR 5(D9) 전까지 `409 same_headset_unsupported`로 차단한다. DB 스키마는 `user_version=7` 유지, 원음 및 `stream_token` 미저장(`Cache-Control: no-store`).
- 독립 리뷰 주요 수정:
  - **P1 #1**: `PipeWireCaptureStream`에 `self._pending: deque[bytes]`를 도입해 `stdout.read(4096)`에 복수 프레임이 들어와도 2..N번째 프레임을 유실하지 않도록 수정(`test_pipewire_capture_stream_preserves_all_multiframe_reads`).
  - **P2 #2**: `handle_stream()` 조기 종료 경로에서 `close_code`만 기록하고 `finally:`가 `stream.close()` 및 `_finalize()`를 먼저 실행해 지연된 클라이언트가 S-D8 자원 해제를 막지 않도록 수정.
  - **P2 #3**: `create_session()`이 `await has_source()` 직후 `stop_event`/세션 잔존 여부를 재검사해 죽은 `201` 응답을 방지(`test_audio_input_create_race_and_concurrent_duplicate_rid`).
  - **P2 #4**: `_next_deadline()`에서 `stop_event`가 설정된 세션을 제외해 종료 중 `delay=0.0` busy-spin 제거.
  - **P2 #5**: `handle_stream()`의 `on_error()`가 `stop_event` 설정 이후 오탐 `audio_input.error: "disconnected"` 발행을 차단.
  - **P2 #6**: `DeviceManager.tick()`에서 `is_maintenance()` 시 `audio_input.stop_all("maintenance")` 호출.
  - **P2 #7**: `_adapter_busy_for_ops()`로 캡처 중 일반 등록/연결/해제/재연결을 차단·지연하고, `disconnect()`·`_can_disconnect_link()`·`delete()`에서 `audio_input` 소유권을 확인·정리 대기.
  - **P3**: `Graph.source()`의 `object.serial is not None` 및 `Graph.source_linked()`의 `source.device is not None` 필수화, `_fail()` 재진입 방지, `read_frame()`의 `pw-cat` 조기 종료 감지, `abort_waiting()` 무발행 롤백, `_pending_ai_requests`/`IntegrityError` 동시 중복 `409 request_conflict`, `stop_session()`/`stop_all_wait()` 타임아웃(`EXIT_TIMEOUT_S + 2.0`) 및 세션 철회 시 `unauthorized` 대기 정리.
- PR #50 후속 검토에서 WebSocket 연결 실패·취소 시 장치와 어댑터 점유를 해제하도록 수정했다. 캡처 중에는 최초 승인한 장치 경로, 주소, 프로필과 노드가 모두 일치해야 한다. 종료된 세션의 요청을 다시 보내면 같은 장치에서 새 캡처가 진행 중이어도 기존 세션에는 `stopped`를 반환한다.
- 최종 검증 결과 (`bluadio-check-tmp:latest`, Python 3.14.11, non-root `nobody`, `bluadio` shim):
  - `ruff format --check .`: **83 files already formatted**
  - `ruff check .`: **All checks passed**
  - `mypy --platform linux src`: **Success: no issues found in 30 source files**
  - `pytest -p no:cacheprovider -q`: **519 passed in 34.44s** (0 failed)
- 미검증 범위 및 비차단 메모: 실제 PipeWire/WirePlumber HFP/HSP 하드웨어(`pw-cat` `PIPEWIRE_PROPS`/`--target`/`bluez5.source-loopback`), `lag_exceeded` 큐 초과 직접 단언, `disconnect()` 실패 후 `latest_users`의 `audio_input` 통합, 실제 PipeWire 초기 덤프에서 소스 전환 검증, `hass-bluadio` `H-D7`·`H-D8` 연동 및 `v1.json` 동기화.

### S-D9 진행 기록 (PR 5, 독립 리뷰 `APPROVE` · 실기기/H-D9 미완료)

- 브랜치 `feat/bluetooth-profile-recovery-d9` (PR #50 병합 후 `main` `0cb6812`에 리베이스). 구현: Gemini. 독립 리뷰: 구현에 참여하지 않은 별도 읽기 전용 검토자(`research` 서브에이전트)가 1차 `REQUEST_CHANGES`(P1 3건, P2 6건, P3 3건) → 2차 최종 확인 **`APPROVE`** 판정.
- 변경 범위: 동일 헤드셋 A2DP ↔ HFP 전환 상태 머신·`PipeWireProfileBackend`([profile_switch.py](src/bluadio/profile_switch.py)), `ProfileBackend` 프로토콜([runtime.py](src/bluadio/runtime.py)), 스트림 시작/종료 훅([audio_input.py](src/bluadio/audio_input.py)), 장치별 동의(`same_headset_switching`)·`preparing` 선확보·유휴 해제 억제·`POST /v1/devices/{id}/restore-output`·재시작 조정·PR #50 `_active_link_users` 통합([devices.py](src/bluadio/devices.py), [api.py](src/bluadio/api.py), [cli.py](src/bluadio/cli.py)), `tests/fixtures/v1.json` 동기화, `tests/test_profile_recovery.py` 추가(`lag_exceeded` 큐 초과 직접 회귀 시험 포함). DB 스키마는 `user_version=7` 유지.
- 독립 리뷰 주요 수정:
  - **P1 #1**: `sync()`가 진행 중인 전환(`preparing`/`capturing`/`restoring`, `_op_tasks`, `_restore_tasks`, `audio_input`)을 건너뛰고 `await current_profile()` 이후 `rec` 동일성 및 `state == before_ts`를 재검사하며, `reconcile_after_restart()`를 `was_needs_rec=True`일 때만 실행하도록 수정(P2 #9: 인프로세스 폴링의 `restore_failed` 자동 해제 차단 포함).
  - **P1 #2**: `_persist_transition()` 및 `_restore_after_transition()`/`restore_output()`의 모든 비동기 대기 후 `self._records.get(did) is not rec` 가드로 삭제 후 SQLite 부활 차단(`test_delete_during_restore_does_not_resurrect_device`), `delete()`에서 `_active_link_users(rec)` 검사 및 `_restore_tasks[did]` 취소 대기, `_op_tasks`/`_restore_tasks` 직렬화, `restore_output()`의 `finally` `fut` 정리, `create_audio_input_session()` `CancelledError` 시 추적 태스크 `_spawn_restore()` 실행.
  - **P1 #3**: `PipeWireProfileBackend.switch_profile()`의 `TimeoutError` 및 `BaseException`(`CancelledError`) 시 `wpctl` 프로세스 종료·수거.
  - **P2/P3**: `v1.json` `POST /v1/devices/{device_id}/restore-output` 전체 장치 payload 동기화 및 키 일치 단언, `wpctl` 타임아웃 시 `outcome_unknown` 및 `unknown` 요청 상태·`recovery` 보존, `_restore_after_transition()`의 불필요한 복구 전환 생략, `_find_profile_index()`의 `available=="no"` 제외 및 `lc3-swb`>`msbc`>`headset-head-unit`>`cvsd` 우선순위(`test_find_profile_index_skips_unavailable_and_prefers_msbc`), 멱등성 선검사 순서, `_active_link_users()` `"unknown"` 보존, `current_profile()` 2초 타임아웃.
- 보수적 정책 메모: `is_speaker_playing`은 명시적 일시정지 상태 계약이 `H-D9`에서 확정되기 전까지 활성/draining 임대를 보수적으로 차단한다(P2 #7).
- PR #51 후속 검토에서 캡처 시간과 어댑터 점유를 전환 전에 검사하도록 수정했다. 동일 어댑터에서는 전환 준비부터 복구가 끝날 때까지 다른 캡처를 차단한다. HFP로 변경하기 전에 원래 A2DP 프로필과 출력 경로를 확인하고 전환 기록을 저장한다. 저장에 실패하면 프로필을 변경하지 않고 `storage_error`를 반환한다.
- 최종 검증 결과 (`bluadio-check-tmp:latest`, Python 3.14.11, non-root `nobody`, `bluadio` shim):
  - `ruff format --check .`: **85 files already formatted**
  - `ruff check .`: **All checks passed**
  - `mypy --platform linux src`: **Success: no issues found in 31 source files**
  - `pytest -p no:cacheprovider -q`: **525 passed in 36.37s** (0 failed)
- 미검증 범위 및 비차단 메모: 실제 PipeWire/WirePlumber 헤드셋 전환·`wpctl` 동작, `switch_profile()` 타임아웃/`CancelledError` 직접 단위 시험, `except TimeoutError` 내 `ProcessLookupError` 억제, `hass-bluadio` `H-D9` 연동 및 `v1.json` 동기화.

### D1–D9 추가 회귀 시험

- [ ] D1–D2 — 재생 중 다른 장치의 재연결 예약, 사용자의 연결 해제, 반복 단절과 BlueZ 조회 실패를 각각 재현한다. 이전 연결의 배터리 보고가 늦게 도착해도 새 연결의 0%를 보존한다.
- [ ] D3 — 두 장치의 상태 변경과 버튼 명령 순서를 뒤바꾼다. 재생 중인 장치가 하나여도 발신 근거가 없으면 이벤트와 제어가 모두 0건이어야 한다. 마지막 등록 해제 전후의 절전 동작을 비교한다.
- [ ] D4 — HA 볼륨 변경 직후 물리 버튼 조작, 음소거만 변경, 반향 지연과 순서 역전을 재현한다. 최종 표시가 장치와 일치하고 추가 쓰기가 없어야 한다.
- [ ] D7–D9 — 프로필 전환 직전·직후 취소, 유휴 정리와의 경합, 캡처 중 단절, A2DP 복구 실패, 복구 요청 중복을 시험한다. 캡처 잔류·다른 장치 출력·사용자 정지 후 재생이 없어야 한다.

### PR #52 동일 헤드셋 사용

- 서비스 전역 차단을 제거했다. 등록 또는 설정에서 장치별 전환을 허용한 뒤 재생 임대를 반환하고 일시정지를 확인한 요청만 전환한다. 별도 마이크 사용에는 전환 동의가 필요 없다.
- 실기기에서는 A2DP 복구, 사용자의 정지 의도 보존, 다른 장치로 출력되지 않는지 확인한다.

### PR #53 장치 음량 조절

- 기존 재생 명령에서 `device_volume` 지원 여부와 연결 세대를 확인한다. 사용자가 선택한 축에만 쓰고 대상이 모호하거나 결과가 불확실하면 재시도하지 않는다.
- 독립 D-Bus의 모의 BlueZ에서 쓰기와 재조회를 시험했다. 실기기에서는 낮은 음량부터 물리 버튼 경합, 재연결과 음소거 유지 여부를 확인한다.

### PR #54 Bluetooth 진단과 실기기 확인

- 서비스 사용자로 `bluadio doctor`를 실행하면 `bluetooth_diagnostics`에서 장치 음량 보고, A2DP·HFP 경로와 캡처·복구 상태를 확인할 수 있다. 별도 설정이 필요 없다. 기존 설치 확인에 사용하는 주소와 상태 필드를 유지한다.
- [한국어 절차](INSTALL.ko.md#헤드셋과-장치-음량-확인)와 [영어 절차](INSTALL.md#check-the-headset-and-device-volume)에 연결 전 확인, 실제 수신 판정, 제어 대상 전환과 오류 복구를 기록했다. 실기기와 HA 연동은 별도 확인 대상이다.

### S-D9 유한 원본 플레이어 실험 (공개 기능 아님)

- 실제 오디오를 쓰지 않는 격리 Linux 컨테이너에서 MPV 0.40.0, PipeWire와 WirePlumber, 가상 출력 A·B로 확인했다. `pause` 후 `aid=no`와 원래 노드 제거는 MPV 프로세스를 유지했으나, A를 재생성한 뒤 `aid=auto`와 음소거 상태의 일시 재생, 오디오 장치 재설정으로도 링크가 8초 안에 복구되지 않았다. B로의 유출은 관찰되지 않았다. 따라서 이 방식은 제품에 연결하지 않았다.
- 내부 대안은 완전 수신된 8 MiB 이하 원본만 메모리에 보존한다. MPV에서 pause와 재생 위치를 직접 읽고 해당 위치가 현재 탐색 범위 안인지 확인한 뒤 디코더를 닫는다. 원래 지정 출력이 다시 준비되면 사본으로 새 디코더를 열어 위치와 링크를 재확인하고 일시정지 상태로 돌려준다. 사본은 한 번만 소비하며 실패 시 재요청하지 않는다. 기존 재생 경로는 기본적으로 사본을 보관하지 않고 API는 내부 인자를 거절한다.
- 최종 가상 실험에서 2.004747초 지점을 닫고 A를 제거·재생성한 뒤 2.005초 일시정지 상태로 복원했으며 재개 후 관측 링크는 A뿐이었다(`tools/finite_resume_probe.py`). 실제 Bluetooth·A2DP·HFP 전환은 시험하지 않았다. Linux 관련 시험은 첫 실행 55건 통과·1건 실패(기존 MPV 응답 mock 형식)였고 mock 수정 후 실패분 1건 통과. 추가 유한 원본 단위 시험 4건과 Ruff 검사를 확인했다.
- 미완료: capability 및 API·임대/세대/명령 순번 확인, 캡처 중 권한 변화 시 중단, 지정 응답과 HA 사용자 의도에 따른 조건부 재개, 양쪽 공동 회귀 및 독립 리뷰. 현재 서비스와 HA에서 활성 곡 전환을 사용할 수 없다.

### S-D9 활성 곡 프로토콜 진행 기록 (HA 연동·독립 리뷰·실기기 대기)

- `finite_headset_resume` capability, 장치별로 허용된 `finite_headset` 보존 요청, `finite_suspend`와 `finite_finish`를 추가했다. 기존 곡 ID·명령 순번, 임대·세대, 연결 세대, 승인과 단일 어댑터 점유를 결속한다. 캡처는 증명당 한 번이며 제어·임대 종료가 발생하면 수음을 중단하고 증명 및 사본을 철회한다. 출력이 복구되고 캡처 종료가 확인되어야 복원·응답을 시작하며, 응답 성공 후 기존에 정한 재개 여부만 적용한다. 내부 복원 인자는 외부 API에서 계속 거절한다.
- Linux 컨테이너 관련 서비스 시험 132건 통과. 이후 잘못된 임대 세대와 응답 실패 시 재개 금지 시험 2건 통과. 모의 수음 중 제어에 따른 즉시 중단, 응답 중 제어 취소, 중복 캡처 거절과 요청 재조회도 확인했다. 실제 Bluetooth, HFP 전환, 장시간 복구와 독립 리뷰는 미검증이다. HA에서 capability를 협상해 요청을 구성하는 후속 작업이 남았으므로 활성 곡 전환은 아직 사용자 기능으로 완료되지 않았다.
- 후속: 출력 준비 상태가 재생 시작 중 바뀌어도 일반 재생을 막지 않도록 보존 조건이 불충분하면 사본만 생략한다. 유한 경로 최종 Linux 시험 14건과 가상 출력 A 재생·B 유출 없음, `mypy --platform linux src` 32개 파일 통과. 실제 사용자 장치 검증은 하지 않았다.
- 독립 리뷰 P2 후속: 사본 복원 때 원본을 재보존하지 않아 같은 곡의 두 번째 Assist 전환이 실패하던 문제를 수정했다. 지원 여부 예비 확인을 위한 `finite_headset_ready`를 추가하고 실제 전환 시 검증은 유지했다. 가상 MPV·PipeWire에서 같은 곡을 연속 두 번 전환해 각각 1.000947→1.001초, 2.001776→2.002초 복원했고 다른 가상 출력 링크는 없었다. 준비 상태 경계 단위 시험 1건, capability 검사 1건, mypy 32개 파일과 Ruff 통과. 실제 장치는 미검증이다.

## 2027-01-01 공동 검토 및 0.14.0 후보

기준은 서비스 15aa045와 HA f149afa이다. 이전 체크박스는 당시의 인수 조건으로 보존한다. S-D1–D9 및 HA 연동 코드는 양쪽 main에 있으며 S-D9의 HA 구현 대기는 해소됐다. 구현과 실기기 인수 판정을 구분한다.

- [x] P1 모의 검증에 이전 연결의 복원 거부와 물리 버튼·음소거·지연 반향·다른 장치 격리를 추가했다. 복구 실패 시 doctor가 원래 헤드셋 확인과 명령 중복 방지를 안내한다.
- [x] P2 Windows 체크아웃에서 셸 CRLF로 배포·서명 시험 61건이 실패했다. LF 원본 547건 통과 후 셸 파일에 LF를 지정했다. 양언어 설치·사용 안내에 HA 0.12.0 조합과 수동 복구 조건을 기록했다.
- [ ] P1 LAN 전환 후 BLE 병행 재생이 크게 개선됐다는 사용자 관찰이 있다. 장시간 안정성과 원인은 미확정이다. 동일 음원·어댑터로 LAN에서 스캔 끔/자동/활성과 GATT 연결 수를 바꿔 진행률, 상태 응답 지연과 끊김을 비교한다. 기본 비활성화와 승인 범위를 유지한다.
- [ ] 실기기에서 D1–D9 재연결·복수 장치 발신자·실제 음량·HFP 취소·수음 종료·A2DP 복귀·원래 출력 외 유출 여부, 실설치 업데이트와 복구를 확인한다. 복원 기능을 지원하지 않으면 복원 명령을 요청하지 않는다.
- 검증 환경은 WSL Ubuntu Python 3.14이다. PYTHONPATH=src python -m pytest -q 549건 통과, Ruff 검사와 포맷 90개 파일 및 mypy src 32개 파일 통과. 양쪽 저장소에 최소 HA와 기준 HA 교차 시험 workflow를 추가했다.

### 0.14.0 배포 후 CI

- [x] 서비스 2c8837c에서 ARM64와 x86_64 빌드·패키지·설치 시험, 서명 및 배포가 성공했다. 공개 자산 6개를 다시 받아 서명과 SHA256SUMS를 확인했다. HA b161e10과 중앙 목록 6ea1c64도 반영됐다.
- 문서·자체 버전 변경과 동일 트리 병합에 대한 검사 선택은 공통 표준 v1.4.0의 기준을 따른다. 교차 검사는 상대 SHA까지 확인하고 증거가 없으면 실행한다. 릴리스 절차는 유지한다. 로컬 판정 시험 24건, 문서 계약 2건 통과.

## 0.14.2 BLE HID 장치 검색 및 AVRCP 미디어 버튼 수정

- [x] `BlueZ.scan(include_all=True)`에서 `Transport="auto"`, `DuplicateData=True` 필터를 사용하도록 수정하고(`scope="audio"`는 `Transport="bredr"` 유지), 초기 `SetDiscoveryFilter` 대기 중 합류 경합을 막고 전환 작업을 어댑터별 직렬화·재시도·정리(`close()`/`finally:`)하도록 보완했다.
- [x] `BlueZ.update()`에서 `scope="devices"`일 때 HID 힌트(`HID_UUIDS`, `0x03C0 <= Appearance <= 0x03FF`, `Icon`, Classic Peripheral `Class`)가 있는 BLE 장치(Static Random·RPA 포함), 페어링된 장치, `ServiceData` 없는 이름 있는 Static Random(`len==2` 유효 hex 바이트) 장치를 허용하고 스마트폰·비콘·센서 잡음을 차단한다. `RSSI` 이후 도착하는 `SCAN_RSP` 속성 변경과 `invalidated` 속성 무효화 신호를 처리한다.
- [x] `Scans.observe()`가 BlueZ `Appearance`/`Icon`/`Class` 힌트로도 `hid_input`을 표시하고, `BlueZ.bonded_devices()` 및 `POST /v1/scans` 시드에 `hid` 힌트와 페어링된 BLE(`AddressType="random"`) 장치를 포함하도록 수정했다(`bonded()` 스피커 목록 유지).
- [x] BlueZ `RegisterPlayer`에 어댑터별 경로(`/org/bluadio/mpris/<adapter>`)와 `CanPlay`/`CanPause`/`CanGoNext`/`CanGoPrevious`/`CanControl`/`Identity`/실시간 `PlaybackStatus`를 등록하고, 비-BlueZ 호출은 `AccessDenied`로 거부한다. `org.bluez.MediaControl1.Connected`를 추적해 단일 연결 기기의 명령을 검증(`verified_source=True`, 다중 연결은 `multiple_candidates=True` 모호 처리)하고, `Proxy` 재생 상태를 `PlaybackStatus`로 동기화한다.
- [ ] 미검증 범위: 실물 BLE 마우스·키보드, 실물 블루투스 스피커 AVRCP 버튼 및 Raspberry Pi 확인.
- [x] 독립 리뷰(GOV-05): 대상 SHA `5215469` (기준 `da70c2a9`), 1차 리뷰(`782ff76`, `REQUEST_CHANGES` 5건) 지적 사항 전원 수정 후 동일 독립 검토자(`gov05_reviewer`) 재검토에서 **`APPROVE`** (blocking 0, non-blocking 3).
  - 후속(non-blocking): (1) 반복 `SetDiscoveryFilter` 거부 시 per-path 백오프/재시도 상한 추가, (2) 재생 중 AVRCP 해제·재등록 시 `PlaybackStatus` 유지/재동기화, (3) `Properties.Get`/`GetAll` `AccessDenied`·`MediaControl1` 무효화/분리 제거/`_media_control_seqs` 경합·교차 어댑터 격리·`proxy.py` 우선순위·`api.py` `hid` 전달·`scope="audio"` BLE 잡음 차단 단위 시험 보강.
  - 검증 근거: 비루트 Linux Docker(`python:3.14-slim`, `tester`, `dbus-daemon`, `openssl`, `curl`) `ruff check .`·`ruff format --check .`(93개)·`mypy src`(32개)·`uv pip check`·`pytest -q` **580 passed in 37.45s**.

## 0.14.3 장치 검색 광고 필터 강화

- [x] `scope="devices"`(`include_all=True`) 검색 시 공용(public)·랜덤(random) 주소 모두 오디오 힌트(`_is_audio_hint`), HID 힌트(`_is_hid_hint`), 또는 `Paired=True` 조건 중 하나를 만족할 때만 관측하도록 `BlueZ.update()`를 강화하고, 힌트 없는 이름 있는 Static Random 허용(`_is_static_random_address`)을 제거했다.
- [x] `tests/test_bluez.py`에 공용 주소 BLE 광고·무힌트 Static Random·비오디오/비입력 클래식 장치 차단, 오디오 힌트(`Class`, `SINK`, `HFP`, `AVRCP`, `Icon`, `Appearance`) 및 경계값 시험, `scope="audio"` 공용 BLE 광고 차단 시험을 추가했다.
- [ ] 미검증 범위: 실물 Raspberry Pi에서의 BLE 마우스/스피커 검색 및 주변 광고 필터링 확인.
- [x] 독립 리뷰(GOV-05): 대상 SHA `23f812a` (기준 `6277448`), 독립 검토자(`gov05_reviewer`) **`APPROVE`** (blocking 0, non-blocking 3).
  - 후속(non-blocking): (1) 동시 `scope="audio"`+`scope="devices"` 실행 시 `"audio": is_audio` 유지 검토, (2) BLE Wearable Audio Appearance(`0x0940..0x097F`) 및 힌트 없는 미페어링 BLE 마우스 실측 후 지원 검토, (3) 대문자 UUID·비정수 `Class`(`None`/`True`)·동시 검색 단위 시험 보강.
  - 검증 근거: 비루트 Linux Docker(`python:3.14-slim`, `tester`, `dbus-daemon`, `openssl`, `curl`) `ruff check .`·`ruff format --check .`(93개)·`mypy src`(32개)·`uv pip check`·`pytest -q` **580 passed in 35.82s**.

### 0.15.0 · 선택형 마우스·트랙볼 상대 이동

- `rel_motion` 기본 제외, 검증된 마우스 노드와 허용 목록 일치 시에만 상대 이동 합산. 100~5000ms 정수 검증, 기본 250ms. 절대 포인터 좌표와 개별 이동 기록은 전달하지 않는다.
- 독립 리뷰에서 지적한 큐 초과 다중 장치 초기화와 새 구독 이전 이동량 폐기를 수정하고 회귀 시험을 추가했다.
- Linux 컨테이너 Python 3.14에서 `pytest -q tests/test_hid*.py tests/test_devices.py` 32건 및 `mypy src` 32개 파일 통과. macOS에서는 D-Bus·procfs 부재와 기존 listxattr 타입 오류로 해당 검증을 Linux에서 수행했다. 컨테이너에 DESIGN.md가 없어 예제 시험은 로컬 `pytest -q tests/test_runtime.py::test_examples`로 통과했다. Ruff 검사·포맷, uv lock --check 통과. 모의 입력·WebSocket 검증이며 실물 장치는 미검증.

### PR #70 이후 표준 HID 키 확장

- 양쪽 표준 키 표와 승인 한도, 장치 응답 및 등록 흐름을 변경했다. 기존 설정은 자동으로 확장하지 않는다. 마우스 이동과 게임패드 아날로그 축은 신규 기본 승인에서 제외했다.
- WSL 모의 환경에서 서비스 소스를 연결한 HA 전체 581건, 서비스 HID·장치·AVRCP·API 48건 통과. 독립 검토에서 발견한 새 키 수신 차단과 구버전 유형 선택 누락을 수정했다. 실기기 미검증.
- 최종 검증 환경은 WSL Ubuntu, Python 3.14.7, Home Assistant 2026.10.4, 서비스 0.15.0 소스 기준이다. 서비스 변경분을 반영한 Linux 소스 사본에서 `PYTHONPATH=src python -m pytest -q` 583건 통과, `mypy src` 통과. 양쪽 Ruff 0.17.8 검사와 포맷 확인 통과.
- `BLUADIO_TEST_SERVICE`와 `PYTHONPATH`를 상대 서비스 경로로 지정해 `python -m pytest -q tests/components/bluadio/*_live.py` 실행. 양쪽 변경본, 기존 HA + 새 서비스, 새 HA + 기존 서비스에서 각 6건 통과. 기존 서비스 소스 사본에 패키지 메타데이터가 없어 처음 4건이 실패했고 해당 사본을 패키지로 설치한 뒤 재검증했다. 모의 Bluetooth 백엔드를 사용했다.

## 복구 안정화 및 확장 작업표

검토 기준은 hass-bluadio 64eab8c와 bluadio 46d9e74다. [설계](DESIGN.md#복구-안정화와-확장-방향)에 따른 후속 작업이다.

### 우선 수정

- [ ] P1 공동 — 전송 전 종료, 생성 중 조회 404, 응답 유실, 지연 도착과 재시작을 재현한다. 중복 생성과 수음 잔류 없이 복구되는지 현재 조합에서 검증한다.
- [ ] P1 서비스 — 프로필 전환 전에 요청을 기록하고 미수신 취소와 생성을 원자적으로 중재한다. 같은 ID의 지연 생성 차단, 저장 실패, 진행 중 충돌과 재시작 후 결과 불명을 검증한다.
- [ ] P1 연동 — 어댑터 이름 변경과 재부팅 후에도 ID가 유지되는지 확인한다. 이전 기본명 충돌 시 HA가 다른 프록시로 명령을 보내지 않는지 공동 시험한다.
- [ ] P2 연동 — 긴 어댑터명과 중복 이름을 포함한 상태 응답을 HA 선택 화면과 대조한다. 표준 HID 키 지원 표시와 실제 설정을 대조한다.

### 후속 기능 후보

- [ ] 1단계 — 진단과 입력 트리거를 기존 API로 검증하고 고빈도 입력 시 지연과 Recorder 부하를 측정한다. HID 기본 승인은 변경하지 않는다.
- [ ] 2단계 — 장치별 연결 정책과 알림 방송을 공동 설계한다. 음량 복귀, 중첩 알림, 사용자 정지와 외부 앱 재생을 시험한다.
- [ ] 3단계 — 출력별 DSP 격리, Music Assistant 호환성과 그룹 일부 실패를 각각 검증한다.
- [ ] 4단계 — 멀티룸 지연 측정, Bluetooth 수신기 공존 시험, 독립 음성 위성의 수음 종료 시험 후 채택 여부를 결정한다.

### 공동 검증과 출시 판단

- [ ] 양쪽 후보 SHA와 HA 최소·현재 지원 버전을 기록한다. 모의 시험과 실기기 결과를 구분하고 복구 계약 변경은 독립 리뷰를 거친다.
- [ ] 실기기에서 72시간 재생과 연결·해제 100회를 시험한다. LAN에서 BLE 끔·자동·활성 및 GATT 연결 수별 끊김, 광고 누락, 응답 지연과 자원 사용량을 비교한다.
- [ ] 망 단절, 양쪽 개별 재시작, 프록시 장애 전환, 삭제 중 단절, 어댑터 재열거, HFP 전환 전후 취소와 A2DP 복귀를 시험한다. 중복 재생, 승인 외 출력, 수음 잔류, 사용자 정지 후 재개는 각각 0건이어야 한다.
- [ ] 실제 HA 화면에서 설치·등록부터 기존 설정 이전, 업데이트 실패·복원, 제거까지 확인한다. 장치와 버전, 실패 및 미검증 범위를 기록한다.

### 복구 및 프록시 선택 수정 검증

대상은 hass-bluadio 4b425e1과 bluadio c2deaf6이다. GPT-6 Codex 구현 및 자체 검사 후 별도 GPT-6 검토자가 두 저장소의 변경분을 독립 리뷰했다. 검토에서 지적한 이전 어댑터명과 삭제된 경로의 이름 재사용, 생성 중 취소 경합, 전환 실패와 재시작을 보완하고 재검토했다.

- [x] 생성 전 요청 기록, POST /v1/audio-input/cancel-missing의 중복 호출·지연 생성 차단, 프로필 전환 중 충돌, HFP 실패 후 정리와 재시작을 모의 장치로 확인했다.
- [x] WSL Python 3.14 가상환경에서 `PYTHONPATH=src python -m pytest -q tests` 584건 통과. `ruff check .`, `ruff format --check .`, `mypy src` 통과.
- [x] 모의 마이크 연동 시험 test_audio_input_live.py는 새 조합 외에 이전 HA 통합 b879402와 새 서비스, 새 통합과 이전 서비스 a4a4f1b에서도 각각 통과했다.
- [ ] 실물 헤드셋·프록시와 브라우저, 실제 망 단절 및 전원 중단은 미검증이다. 진단 화면과 고정 ID 액션은 후속 과제다.

## 자동화별 알림 재생 방식

- [x] 안내 옵션 검증과 mpv 스트림별 덕킹, 취소·실패 복원 구현. 독립 리뷰 후 출력 재설정, 중첩 안내 볼륨, 종료 확인 처리를 보완했다.
- [x] Linux Docker pytest 588개 통과. tools/audio_smoke.py에서 실제 mpv와 PipeWire 가상 출력으로 두 시험음 혼합과 원래 음량 복원 확인. 변경 Python 파일 Ruff와 서비스 두 모듈 mypy 통과. HA 교차 시험 6개 통과.
- [ ] 실제 Bluetooth 및 유선 스피커의 출력과 전환 확인.

## S-SS — Sendspin 자동 전환 (모의 검증 완료, 실기기 검증 대기)

- [x] S-SS1 / H-SS1 — `aiosendspin>=14.0,<15`(14.0.2, 의존성 7종 라이선스 파일 확인), SQLite schema v8(`sendspin_config`·`sendspin_clients`), 불투명 UUID `client_id`와 CSPRNG Noise 정적 키, `FileClientPairingStore`(0600, 삭제 시 정리), `v1.json["sendspin"]` 계약 fixture, 기본 꺼짐·유휴 임대 0건·미승인 서버 거절을 구현하고 모의 시험했다. 기존 23개 핵심 API 계약과 `v7→v8` 기존 데이터 보존을 유지한다.
- [x] S-SS2 / H-SS2 — `purpose=playback`의 선택 `source`/`source_request_id`, 조건부 전환(`POST /v1/leases/{id}/handoff`, 전체 임대 식별 필드 반환), 양방향 선점 기본 꺼짐, 보호 상태(그룹·범위 불명·일시정지·stopped/모호·안내 방송·마이크 수음/restore_failed·draining·`keep_connected=false`) 차단, 첫 프레임 타임스탬프 리드타임 검사, 4 MiB/5초 메모리 선버퍼, 미확인 종료 시 `draining` 격리(`PipeWireSendspinOutput.stop()` 재호출 시 오판 수정), 교차 도착 청크 차단을 구현·모의 시험했다.
- [ ] S-SS3 / H-SS3 — 개별 음량·음소거 에코 억제 및 `group_scope != "single"` 제어 차단은 모의 시험 완료. 실제 Music Assistant 서버 및 Bluetooth A2DP에서 첫 음절, 시작 지연, `aiosendspin 14.0.2` `GroupUpdatePayload` 범위 정보 협상, 개별 음량·물리 버튼, 장시간 공존과 다른 방 오출력 0건 확인이 남아 있다.
- [ ] S-SS4 / H-SS4 — Sendspin 임대 중 `announce` 거절 및 `sendspin_local_announce` 미광고는 모의 시험 완료. 실제 MA 직접 방송·조건부 위임·로컬 혼합 실측은 남아 있다. 한·영 README를 갱신했다.

### S-SS 검증 및 독립 리뷰 (GOV-05)

- **대상:** `feat/sendspin` 브랜치 미커밋 작업본 (`main` 대비 `cfce786` 기준). 구현: Gemini Neon / Execution.
- **독립 리뷰:** 구현에 참여하지 않은 읽기 전용 별도 서브에이전트(`GOV-05 Sendspin Reviewer`, `pro`)가 양쪽 저장소 변경분 검토. 1차 `REQUEST_CHANGES` (차단 7건):
  1. `PipeWireSendspinOutput.stop()` 타임아웃 후 재호출 시 `self._process` 조기 해제로 인한 오판 → `returncode is not None` 확인 전까지 유지하도록 수정 및 회귀 시험 추가.
  2. `_persistent_identity()`의 `client_id` 기반 결정론적 키 유도 → `os.urandom(32)` CSPRNG 시드로 교체 및 회귀 시험 추가.
  3. `check_handoff()`의 `stopped`/`None` 허용 → `server_playback_state != "playing"` 전면 차단 및 회귀 시험 추가.
  4. `audio_input_busy()`의 `audio_input.state == "capturing"` 및 `restore_failed` 누락 → 조건 보강.
  5. HA MA 위임 URL/대상 검증 부재(아래 `hass-bluadio/TASKS.md` 참조).
  6. HA Sendspin 중 `assist`/`next`/`previous`/`sound_mode` 우회(아래 참조).
  7. HA `BridgeError.code` 기본값 누락(아래 참조).
  비차단 보완: `on_speaker_removed()` 고아 정리, `set_volume`/`set_mute` 상태 이벤트, `_push_availability` 에코 키 오염 제거, `handoff` 타임아웃 시 `draining` 기록, `api.py` `and` 조건, `FileClientPairingStore` 0600 적용.
- **재검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .` 통과, `ruff format --check` 통과, `mypy src` 36개 파일 통과, `python -m pip check` 통과, `python -m pytest -q` **602 passed in 55.77s**.
- **미검증 범위:** 실제 MA 서버·실물 Bluetooth A2DP·실제 `pw-cat` 지연/링크 검증, `GroupUpdatePayload`의 실행 시 단일 대상 증명(현재 `aiosendspin 14.0.2`에는 `group_scope` 필드가 없어 기본 `unknown`으로 안전 차단됨). 원격 push·배포 미실시.

### PR #71 독립 리뷰 조치 (S-R1..S-R6)

- **S-R1 (`stream/clear` 및 세대 전환):** `PipeWireSendspinOutput`에 `_clear_epoch`를 추가해 진행 중인 `write_pcm`이 이전 PCM을 쓰지 않도록 하고, `SendspinManager` 활성 재생 큐를 `(stream_generation, server_timestamp_us, payload)` 기반으로 전환해 전체/부분 `stream/clear`와 재생 중 `stream/start` 세대 변경 시 이전 프레임을 제거한다.
- **S-R2 (큐 초과 및 지연 프레임):** 고정 `Queue(maxsize=256)`의 묵시적 드롭을 제거하고 바이트(4 MiB)/시간(6.0초) 상한 `active_buffer`로 교체했다. 초과 시 `sendspin.error("buffer_overflow")` 발행 및 임대 해제로 명시적 복구하며, 기한이 지난 프레임은 `dropped_late_frames`로 집계해 폐기한다.
- **S-R3 (양방향 `group_scope` 보호):** `mpv -> sendspin` 선점 시 `_on_audio_chunk`와 `check_handoff` 모두 `group_scope == "single"`과 `_mpv_preemptable(lease)`를 실행 시점에 재검증한다.
- **S-R4 (첫 프레임 재생 기한):** `AioSendspinTransport`의 `required_lead_time_ms=800.0`, `min_buffer_ms=500.0`으로 상향하고, `validate_acquire`·`check_handoff`·`output.start()` 직후에 `first_frame_ts_us` 기한을 재검증한다.
- **S-R5 (음량·음소거 명령 협상):** `ClientHelloPlayerSupport.supported_commands`와 `SendspinClient(..., state_supported_commands=...)` 모두에 `[PlayerCommand.VOLUME, PlayerCommand.MUTE]`를 선언했다.
- **S-R6 (재연결 및 상태 보고 복구):** `send_player_state` 전송 성공 뒤에만 `available_reported`를 갱신하며 실패 시 `state_report_failed` 오류 발행 후 `tick()`에서 재시도한다. 연결 실패/단절 시 지수 백오프로 재연결하되 이전 재생은 자동 재개하지 않는다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 4개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **608 passed in 49.82s**.
- **미검증 범위:** 실제 MA 서버 협상, 실물 Bluetooth A2DP·PipeWire 출력, 장시간 재생·시계 드리프트 안정성.

### PR #71 2차 독립 리뷰 조치 (S-R7..S-R9)

- **S-R7 (`stream/clear` 이후 승인 대기 요청 무효화):** 전체 `stream/clear` 및 첫 프레임을 제거하는 부분 `stream/clear` 수신 시 `pending_request`를 폐기하고 `stream_generation`을 올려 이후 도착한 새 프레임에서 새 `request_id`와 기한을 재발급한다. `validate_acquire`·`check_handoff`에서도 `prebuffer` 선두 타임스탬프 일치를 강제해 이전 요청 ID 승인을 차단한다.
- **S-R8 (실제 프로토콜 Client ID 분리 노출):** 기존 SQLite `client_id`와 Noise `identity_seed`·페어링 파일은 보존하고, `SendspinTransportBackend.protocol_client_id()`와 공개 상태의 `protocol_client_id` 필드로 실제 `identity.peer_id`를 별도 제공한다.
- **S-R9 (실제 PipeWire 출력 버퍼 초기화):** `PipeWireSendspinOutput`에 `_io_lock`을 도입해 `clear()` 시 `_clear_epoch`를 선증가해 대기 중인 `write_pcm`을 건너뛰고, 기존 `pw-cat` 프로세스를 종료 확인한 뒤 같은 검증 싱크에 새 `pw-cat`을 재기동한다(종료 미확인 시 중복 실행 없이 `sink_missing` 실패). `_play_loop`가 `pending_output_clear_epoch`를 직렬 실행한다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 5개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **611 passed in 41.53s**.
- **미검증 범위:** 실제 MA 서버 협상, 실물 Bluetooth A2DP·호스트 PipeWire 출력(`pw-cat` 재기동 시 실제 오디오 끊김·지연 실측 포함), 장시간 재생·시계 드리프트 안정성.

### PR #71 3차 독립 리뷰 조치 (S-R10)

- **S-R10 (`config_revision` 영속 저장 및 공개 응답):** `PUT /v1/sendspin/config`에 선택적 `config_revision`(문자열 1..128자, 제어 문자 금지)을 받아 SQLite에 영속 저장하고 `GET`/`PUT` 응답(`public_config()`)에 포함했다. 서버 URL은 계속 노출하지 않는다. 양쪽 `v1.json`의 `GET`/`PUT /v1/sendspin/config` 응답에 `config_revision: null`을 추가했다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 2개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **612 passed in 53.07s**.
- **후속 범위:** `S-R11`(부분 `stream/clear`의 PipeWire 미래 프레임 회수), 실시간 동기화·자연 종료·포맷 변경, 실제 MA·Bluetooth·로컬 TTS 혼합 실측.

### PR #71 4차 독립 리뷰 조치 (S-R12)

- **S-R12 (설정 트랜잭션 직렬화 및 완료 확인):** `apply_config()`를 `_config_lock`으로 직렬화하고 `requested_revision`·`config_revision`(적용 완료본)·`config_status`(`applied`/`applying`/`draining`/`failed`)를 분리했다. 기존 출력·연결 종료(`_teardown_speaker()`)가 모두 확인된 뒤에만 `config_revision`을 갱신하고 `config_status="applied"`로 전환한다. 종료 미확인 시 `draining`, 예외 시 `failed`를 반환하고 이전 `config_revision`을 유지한다. 양쪽 `v1.json`을 동기화했다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 2개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **613 passed in 50.28s**.
- **후속 범위:** `S-R11`(부분 `stream/clear`의 PipeWire 미래 프레임 회수), 실시간 동기화·자연 종료·포맷 변경, 실제 MA·Bluetooth·로컬 TTS 혼합 실측.

### PR #71 5차 독립 리뷰 조치 (S-R13..S-R15)

- **S-R13 (종료 실패 후 재시도 보호):** 적용 완료 설정과 변경 요청 설정(`_requested_config`)을 분리하고 미확정 종료 대상(`_pending_teardown`)을 유지한다. 재시도 시 미확정 종료 대상의 종료를 재확인하고, `_SpeakerSession` 및 `transport.connected_server()`가 요청과 다른 서버·경로를 가리키면 `config_status="failed"`로 막아 잘못된 서버가 `applied`로 처리되지 않도록 했다.
- **S-R14 (설정 트랜잭션 영속화):** SQLite `sendspin_config` 본문에 `requested_revision`, `requested_config`, `config_status`, `pending_teardown`을 함께 저장하고 `_load_config()`가 미완료(`failed`/`draining`/`applying`) 상태를 재시작 후에도 `applied`로 덮어쓰지 않고 보존한다.
- **S-R15 (전송 계층 연결 종료 확인):** `AioSendspinTransport._disconnect_unlocked()`에서 `disconnect()` 성공과 `client.connected is False`를 확인할 때까지 `_clients` 참조를 유지하고 예외를 상위로 전파하도록 수정했다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 3개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **616 passed in 61.39s**.
- **후속 범위:** `S-R11`(부분 `stream/clear`의 PipeWire 미래 프레임 회수), 실시간 동기화·자연 종료·포맷 변경, 실제 MA·Bluetooth·로컬 TTS 혼합 실측.

### PR #71 6차 독립 리뷰 조치 (S-R16, S-R17)

- **공통 연결 허용 게이트 도입:** `_pending_disables_or_changes_speaker()`와 `_can_connect_speaker()`를 단일 기준점으로 추가하고 `_connect_epoch`·`has_session`·`_revoked`·`_inflight_connects`·`_teardown_tasks`를 도입해 최초 연결, 자동 재연결(`tick()`·`_on_disconnect()`), 설정 변경, 서비스 재시작, 인증 복구(`on_session_change()`), 준비 판정(`_compute_ready()`) 경로가 모두 같은 허용 조건을 검사하도록 통합했다.
- **S-R16 (비활성화 실패 후 재시작 재연결 차단):** `_pending_teardown` 대상 및 미완료 요청이 비활성화/변경하려는 스피커의 신규·자동 재연결을 금지하고, 미완료 정리를 `tick()`·`on_session_change(authorized=True)`에서 우선 재시도한다. 다른 정상 스피커의 연결·재생은 유지한다(`_pending_disables_or_changes_speaker()`).
- **S-R17 (HA 권한 철회 후 재연결 차단):** `api.py`에서 `has_session`을 연결하고 `revoke()` 시 `_revoked=True` 및 `_connect_epoch` 선증가, `_reconnect_tasks`·`_inflight_connects`·`_teardown_tasks` 취소·수거, 미확인 종료 대상 영속화를 수행한다. 인증 복구(`has_session() == True` 및 `on_session_change(authorized=True)`) 전까지 신규 연결을 차단하며, 진행 중이던 연결이 완료 직후 무효화되면 즉시 해제한다. 사용자 설정과 페어링 키는 보존한다.
- **검증 (Linux Docker `python:3.14-slim`, 비root `tester`, `dbus-daemon`·`openssl`·`curl`):** `ruff check .`, `ruff format --check`(변경 3개 파일), `mypy src`(36개 파일), `pip check`, `pytest -q` **618 passed in 48.05s**. 상대 `hass-bluadio` Docker 교차 검증도 현재 HA **617 passed in 51.87s**, 최소 HA **617 passed in 50.63s** 통과.
- **후속 범위:** `S-R11`(부분 `stream/clear`의 PipeWire 미래 프레임 회수), 실시간 동기화·자연 종료·포맷 변경, 실제 MA·Bluetooth·로컬 TTS 혼합 실측.

### PR #71 7차 독립 리뷰 조치 (S-R18, S-R19)

- S-R18 — 권한 철회 후 백그라운드 또는 재등록 중 종료가 확인되고 남은 출력·임대·연결이 없을 때만 종료 대기 기록을 삭제하고 저장한다. 미완료 설정의 비활성화·경로 변경 보호는 유지한다.
- S-R19 — 설정 변경, 종료 재시도, 재등록과 장치 제거가 같은 잠금을 사용한다. 이전 세대의 재시도는 폐기한다. 종료와 서버 교체가 겹쳐도 새 연결을 취소하지 않는다.
- 추가 회귀 3건은 수정 전 실패하고 수정 후 통과했다. Linux Docker Python 3.14 비root 환경에서 Ruff·mypy 및 서비스 전체 621건 통과. 첫 전체 실행에서 CLI 경로 누락으로 1건 실패 후 가상환경을 활성화해 전체 재검증했다. HA 2026.8.0·2026.10.4에서 각 25건의 Sendspin 시험(서비스 교차 시험 포함)이 통과했다. 별도 검토자 1명이 변경분을 검토해 차단 결함을 발견하지 못했다. 실제 MA·Bluetooth·PipeWire 출력은 미검증이다.

### S-R11 부분 stream/clear 후속 작업

- 쓰기 중인 청크를 포함해 출력에 제출한 최대 시작 시각이 취소 경계 이상이면 쓰기 대기를 중단하고 같은 재생 루프에서 출력을 초기화한다. 재생 여부가 불확실한 청크는 재전송하지 않는다.
- 막힌 쓰기 중 취소 및 같은 시각의 대체 청크 재생 시험이 수정 전 시간 초과, 수정 후 통과했다. WSL Python 3.14에서 서비스 전체 621건과 HA 2026.10.4 Sendspin 25건(서비스 교차 시험 포함) 통과. 독립 정적 리뷰 1명, 차단 결함 없음.
- 실제 PipeWire 및 Bluetooth에서 경계 직전 손실과 잔여 재생 시간은 미측정이다. 실시간 동기화, 자연 종료, 포맷 변경은 별도 후속 작업이다.

### Sendspin 실시간 동기화·자연 종료·포맷 변경

- [x] 동기화된 로컬 시각 기준으로 PCM을 전송한다. 대기 중 시계 보정, 동기화 상실, 과도한 미래 시각과 멈춘 시계, 대기 한도에 도달한 정상 청크를 모의 검증했다.
- [x] 활성 재생의 마지막 예약 청크와 pw-cat EOF 완료까지 임대를 유지한다. EOF 도중 새 시작이 오면 이전 종료가 새 재생을 해제하지 않는다.
- [x] 48→44.1→48kHz 전환 시 기존 임대에서 출력을 다시 시작하고 구 포맷 청크를 버린다. HA 공개 계약 변경 없음.
- 독립 정적 리뷰 1명이 지적한 무기한 대기와 경계 조건을 수정했다. WSL Python 3.14 서비스 625건(Sendspin 35건 포함), HA 2026.10.4 Sendspin 25건(서비스 교차 시험 포함), Ruff 검사·포맷 및 변경 서비스 모듈 3개 mypy 통과.
- [ ] 실제 Music Assistant와 PipeWire·Bluetooth에서 장시간 시차, 자연 종료의 마지막 음절, 포맷 전환 공백과 다른 방 오출력 여부를 측정한다. 현재 출력 지연은 50ms 추정치다.

검증 명령은 각 저장소 루트에서 실행했다. 서비스는 WSL Python 3.14.7과 aiosendspin 14.0.2, HA는 2026.10.4 환경을 사용했다.

- 서비스 전체 `python -m pytest -q`, 집중 시험 `python -m pytest tests/test_sendspin.py -q`
- `ruff check src/bluadio/runtime.py src/bluadio/sendspin*.py tests/test_sendspin.py`, 동일 경로에 `ruff format --check`
- `mypy src/bluadio/runtime.py src/bluadio/sendspin.py src/bluadio/sendspin_audio.py`
- HA `BLUADIO_TEST_SERVICE=../bluadio PYTHONPATH=.:../bluadio/src python -m pytest tests/components/bluadio/test_sendspin*.py -q`

### Sendspin 제어 채널과 상태 보고 복구

- [x] 개인 스냅샷은 공유 이벤트 순번을 유지한다. 일반 이벤트와 Sendspin 이벤트 중 하나라도 구독자가 없으면 시작을 허용하지 않는다. 재구독해도 미승인 요청을 복원하지 않는다. 서버 재연결 성공 시 이전 단절 오류를 해제한다.
- [x] 시작 거절·만료 후 참여 불가를 알린 뒤 다음 점검에서 가용성을 재평가한다. 미전송 거절이 남아 있으면 새 스트림을 받지 않는다. 연결이 없거나 2초 내 상태 보고에 실패하면 성공으로 기록하지 않는다. 양방향 선점은 단일 대상 검증 조건을 유지하고 mpv 재생 중 범위가 불명확하면 참여 가능으로 광고하지 않는다.
- [x] 독립 정적 리뷰 1명이 지적한 새 재생과 이전 거절 보고 간 경합, 상태 보고 무기한 대기를 수정했다. 해당 조건과 실패 후 재시도, 단절 후 전송 실패 시험을 추가했다. 재검토에서 추가 차단 결함은 발견되지 않았다.
- [ ] 실제 Music Assistant와 PipeWire·Bluetooth에서 단절·재연결, 음향 지연, 그룹 전환과 오출력 여부를 확인한다. 현재 group/update에는 구성원 수가 없으므로 단일 대상 전환을 검증하려면 서버 지원이 필요하다.

검증은 WSL의 양쪽 로컬 작업본으로 진행했다. MA 서버·무선 장치·오디오 출력은 모의 구현이다.

- 서비스 Python 3.14.7, aiosendspin 14.0.2에서 `python -m pytest -q` 628건 통과(Sendspin 38건 포함). `ruff check src tests`, `ruff format --check src tests`, `mypy src` 통과.
- HA 2026.8.0과 2026.10.4에서 `BLUADIO_TEST_SERVICE=../bluadio PYTHONPATH=.:../bluadio/src python -m pytest -q tests/components/bluadio` 각각 627건 통과(Sendspin 교차 시험 11건 포함). `ruff check custom_components tests`, `ruff format --check custom_components tests` 통과.
- 독립 정적 리뷰에서 이전 거절 보고와 신규 시작 간 경합, 상태 보고 대기 상한 누락을 발견해 수정했다. 재검토에서 추가 차단 결함은 발견되지 않았다.

### Sendspin 동적 코드 페어링

- [x] 코드 표시 120초가 지나면 진행 중인 페어링 취소를 요청하고 취소가 끝날 때까지 새 창을 차단한다. 실제 aiosendspin 루프백 서버에서 코드 입력 대기 중 만료 시 서버가 중단을 확인했다. WSL 전체 630건과 Ruff·mypy 통과.
- [ ] 실제 Music Assistant와 HA 화면에서의 최초 페어링, Bluetooth 출력은 미검증이다.

### Sendspin 로컬 안내와 출력 관리

- [x] 임대·스트림·안내 세대를 검증하고 음소거와 초기화 시 진행 중인 안내와 지연 요청을 취소한다. 일반 재생과 Sendspin의 안내를 분리하고 종료 실패 시 재정리를 위해 항목을 보존한다. 독립 재검토에서 확인한 시간 초과 응답을 504로 처리하고 HA 교차 시험을 추가했다.
- [x] Linux ARM64 Python 3.14 컨테이너의 일반 사용자 환경에서 `python -m pytest -q` 636건 통과. 최초 환경의 D-Bus 미설치와 root 실행 문제를 해결한 뒤 재검증했다. Ruff 검사·포맷, mypy src, ShellCheck 통과.
- [x] `tools/audio_smoke.py`의 실제 mpv·PipeWire 가상 출력에서 단일 출력 혼합과 프로세스 종료 확인. 최초 컨테이너의 종료 프로세스 회수 시간 초과는 tini 하위에서 재시험해 통과했다. Linux ARM64 빌드와 `tools/package_smoke.py` 통과.
- [x] HA 변경과 함께 2026.8.0 및 2026.10.4에서 각각 전체 636건 통과. 양쪽 v1 예제 일치 확인.
- [ ] 실제 Music Assistant와 Bluetooth 스피커에서 음소거·재연결·지연을 검증한다.

### Sendspin 재생 시작과 음량 동기화

- [x] 44.1/48kHz 초기 버퍼, 대기·재생 중 음량과 음소거, 연결 세대 검증, 물리 음량 전환과 에코 억제를 반영했다. 독립 검토에서 지적된 필드별 갱신과 동일 음량 재쓰기 문제를 수정했다. 최종 선별 시험에서 Linux 서비스 10건과 HA 통합·교차 시험 7건이 통과했다. Bluetooth와 출력은 모의 환경이다.
- [x] Raspberry Pi 3에서 서비스만 임시 적용했다. 첫 패킷 여유 728ms, 승인 후 671ms, 출력 연결 후 −1134ms를 측정했다. Bluetooth 시작 준비 시간을 늘리고 출력 활성 상태 변화를 알린 뒤 관련 시험 6건 통과. 실제 MA 환경음 재생, 양 채널 활성, HA→MA 15%와 MA→HA 16%, 물리 음량 스위치 활성화 가능 상태, 정지 후 ready를 확인했다.
- [ ] 양쪽 수정본을 적용한 대기 중 동기화, 사용자 승인 후 물리 버튼 연동 및 장시간 음 끊김 여부는 별도로 확인한다.
- [x] 연속 PCM 공급 여유 150ms를 적용하고 시작 시각·초기화·과부하 관련 시험 9건 통과. Raspberry Pi 3에서 44.1kHz 환경음 재생 중 약 15초간 pw-cat 오류 누계 99 유지, Bluetooth 출력 오류 0. 시작 구간의 오류와 장기 청취 품질은 별도 확인이 필요하다.
- 재현 환경은 Linux Python 3.14 및 잠금 파일의 aiosendspin 14.0.2다. `python -m pytest -q tests/test_sendspin.py tests/test_avrcp_bluez.py -k "negotiated_burst or output_delay_measurement or negotiates_volume or bluez_media1"` 6건, 연속 공급 변경 후 `python -m pytest -q tests/test_sendspin.py -k "negotiated_burst or stream_clear_active or idle_sendspin_start or active_buffer_overflow"` 9건이 통과했다. 청취상 끊김은 개선됐으나 완전 해소는 미확인이다.
- [x] 승인 요청부터 실제 출력 확인까지 측정해 다음 재생 준비 시간을 조절하고 같은 그룹 정지와 스트림 종료가 함께 오면 남은 출력을 취소한다. Linux Python 3.14에서 `python -m pytest -q tests/test_sendspin.py tests/test_runtime.py -k "test_examples or idle_sendspin_start or output_delay_measurement or negotiated_burst or handoff_blocks_ambiguous"` 12건 통과. 변경 전 실기기에서 일시정지 신호 뒤 약 2.78초의 잔여 재생을 확인했다. 변경 후 실기기 시간은 미측정이다.
- 독립 검토 후 승인 만료나 선행 시간 부족 시 다음 재생의 초기 준비 예산을 복원한다. 위 12건 재검증 통과.


### PR #80 후속 검증

- [x] 그룹·연결과 활성 임대 또는 대기 경로를 검증하고 스피커별 입력 버퍼 시간, 지연 폐기 또는 캐시 대기 횟수를 제공한다.
- [x] WSL Python 3.14 모의 환경에서 서비스 전체 646건 통과. 실제 Bluetooth 출력, Music Assistant 및 사용자 환경 끊김은 미검증.
- [x] 0.20.0에서 그룹 선점 대상, 최근 오류 시각과 업데이트 실패 기록을 검증했다. 독립 리뷰 지적에 따라 이전 실패가 새 Sendspin 요청 만료를 가리지 않도록 수정하고 실제 업데이트 완료 시각을 전달한다. 수정 후 서비스 646건과 Ruff, 잠금 파일 검사를 통과했다.
