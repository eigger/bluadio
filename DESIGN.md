# Bluadio 독립 서비스 설계

[공통 원칙](AGENTS.md) · [구현 순서와 시험 기록](TASKS.md)

설계 기준 · Linux / Raspberry Pi OS · Python asyncio · API v1

사용자가 Home Assistant에서 스피커를 선택하면 해당 방의 Bluadio가 페어링하고 오디오를 전송한다. HA는 네트워크로 접근한다. Music Assistant, MQTT, ESPHome 및 HA 호스트의 Bluetooth 어댑터는 필요하지 않다. HA 화면과 엔티티 정책은 [통합 설계](../hass-bluadio/DESIGN.md)에 정의한다.

## 출시 판단 기준

재생 안정성, 정확한 출력 선택과 장애 복구를 우선한다. 설치·제거 편의성도 첫 출시의 필수 조건이다. 지원 SBC에서 기본 설치·제거는 각각 한 명령으로 끝나야 한다. 정상 경로에 Docker, YAML 편집, 수동 서비스 등록이 없어야 한다. 사전 조건 실패 시 변경 없이 원인과 해결 방법을 표시한다. 설치 중단 후 재시도와 제거 후 재설치를 검증한다.

## 첫 버전의 동작

1. 오디오 세션 사용자로 서비스를 시작한다. 최초 실행에서 bridge_id(UUID)와 인증 정보를 별도로 생성하고 재시작 후에도 유지한다. 설치기가 등록용 일회용 코드를 표시한다.
2. 사용자가 즉시 검색을 요청하면 BlueZ에서 지정 어댑터의 Classic(BR/EDR) 검색을 최대 30초 수행한다. 스캔은 어댑터별로 공유하고 마지막 요청이 끝나면 소유한 검색 세션을 해제한다. 이름이 같으면 주소 끝자리로 구분한다. A2DP Sink 지원 미확인 후보는 표시를 구분하고 서비스 탐색 후 최종 판정한다.
3. HA에서 사용자가 명시적으로 승인한 후보와 경로에 한해 pair 임대를 확인한 뒤 페어링한다. 제한 시간 동안 해당 장치에만 BlueZ Agent 요청을 허용한다. BlueZ는 페어링하지 않은 기기를 검색이 끝나고 약 30초 뒤 잊으므로, 기기가 없으면 승인된 주소만 최대 12초 다시 찾는다. 그래도 없으면 bond_missing이다. 다시 찾기와 페어링이 합쳐 32초를 넘으면 CancelPairing을 보내고, 답이 없으면 그 기기를 BlueZ에서 지워 끝난 것을 확인한 뒤 timeout으로 끝낸다. 끝났는지 확인하지 못한 경우에만 어댑터를 재부팅까지 막는다. 첫 버전은 Just Works 방식만 지원한다. PIN 입력 등 미지원 요청은 거부하고 이유를 반환한다.
4. 기존 bond는 재사용한다. A2DP Sink 확인 뒤 실제 A2DP 연결(`ConnectProfile`, 최대 18초)을 확인한 경우에만 등록을 저장하고 `speaker.added`를 발행한다. `pair_task` 전체 제한 시간은 55초다. 연결이 실패하면 등록하지 않고 이번 작업이 만든 bond만 삭제하며, 연결 응답을 알 수 없으면(`radio_pending`) 추가 삭제 호출 없이 어댑터를 격리한다. 경로에 `keep_connected: true`가 설정된 경우 페어링·자연 종료·`stop`·`DELETE /v1/leases/{lease_id}` 시 MPV 출력과 임대만 해제하고 Bluetooth 연결은 유지하며, `disconnect=true`, `cmd="disconnect"`, `cmd="switch_to"`, `keep_connected` 해제, 페어링 취소 시에는 연결을 끊는다. 다른 스피커의 새 연결이 단일 연결 어댑터에서 `disconnected`로 실패하면 같은 어댑터의 유휴 연결 스피커를 해제한 뒤 1회 재시도한다. 다른 앱이 등록한 기존 bond는 자동 삭제하지 않는다. `keep_connected`가 꺼진 스피커가 임대 없이 스스로 연결하면 10초 동안 소리가 없을 때 연결을 끊는다. BlueZ의 A2DP 전송이 모두 idle이고 PipeWire에서 그 장치의 노드(통화 포함)가 running이 아니어야 소리가 없는 것으로 본다. BlueZ에 A2DP 전송이 있는데 서비스 세션의 PipeWire가 그 장치를 모르면 다른 세션이 쓰는 것으로 보고 끊지 않는다. A2DP 전송도 장치도 없으면 오디오 없이 연결만 된 것이다. 상태를 확인할 수 없거나, 어댑터가 검색 등 다른 작업에 쓰이거나, 유지보수 중이면 끊지 않는다. 한 번에 한 대만 끊는다. 바로 다시 연결하는 스피커는 10분에 3번까지만 끊는다. 끊는 동안 온 임대와 검색 요청은 거절하지 않고 최대 8초 기다린다.
5. 재생 시 연결하고 WirePlumber가 만든 해당 스피커의 A2DP 출력 노드를 기다린다. MPV에 대상 출력을 지정한 뒤 URL을 연다. 대상이 없으면 재생을 실패시키며 기본 출력으로 우회하지 않는다. 실행 중 노드 소멸 시에도 자동 이동을 차단한다.
6. 연결 해제는 등록을 유지한다. `DisconnectProfile(A2DP Sink)` 이후에도 `Connected`가 남아 있거나 프로필 해제가 실패한 다중 프로필 스피커(AVRCP·HFP 등)는 `Device1.Disconnect()`로 전체 연결을 끊는다. 등록 삭제는 확인 후 재생 및 재시도를 취소하고 Bluadio 등록을 지운다. OS 페어링 해제는 별도 명시적 선택으로만 수행한다.

## 구성과 상태

| 책임 | 동작 |
|---|---|
| API | aiohttp 비동기 HTTP와 WebSocket, 인증, 요청 검증, 작업 취소 |
| Bluetooth | dbus-fast로 BlueZ Adapter1, Device1, Agent1 신호 구독. 서비스 재시작 시 객체 재탐색 |
| 저장소 | 로컬 SQLite에 bridge_id, speaker_id(UUID), device_key와 선택한 adapter_id를 저장. device_key와 speaker_id 각각에 유일성 제약. OS에 Bluetooth 키 관리 위임 |
| 재생 | 스피커별 MPV 프로세스와 전용 JSON IPC 소켓. 기본 설정·영상·외부 스크립트 비활성화. 사용자 전용 런타임 디렉터리 사용 |
| 상태 | 연결과 재생을 별개로 관리. MPV file-loaded, pause, volume, mute, end-file 및 프로세스 종료를 관찰해 실제 상태 전달 |

스피커 여러 대를 등록할 수 있다. 첫 버전은 어댑터당 활성 재생 한 대로 제한한다. 일시정지 중에도 점유한다. 같은 어댑터의 용량을 초과하는 재생 요청은 busy로 거절한다. 서로 다른 어댑터는 각각 독립 재생할 수 있도록 설계한다. 같은 어댑터의 다중 출력은 아래 검증을 통과한 조합에서만 선택적으로 허용한다. 그룹 간 정밀 동기화는 후속 범위다. 안내 후 복원은 M3을 따른다.

스피커별 명령을 직렬화한다. 새 재생과 정지는 진행 중인 연결을 취소할 수 있다. 동일 임대에서 곡을 바꿀 때는 command_seq로 이전 곡의 이벤트를 무시한다. 임대 세대는 HA만 부여한다. 연결 대기는 재시도 포함 최대 20초다. 재생 도중 연결이 끊기면 출력을 중단하고 오류를 전달한다. 복구 후 오래된 알림을 다시 재생하지 않는다. 서비스 재시작 시 등록과 복구 기록을 읽고 재생은 재개하지 않는다.

## 스피커별 관리

- 등록할 때 또는 나중에 한글과 공백을 포함한 표시 이름을 지정할 수 있다. 앞뒤 공백을 제거하고 빈 입력은 기본 이름으로 복원한다. device_name은 Bluetooth 원래 이름, display_name은 HA가 관리하는 별칭의 로컬 사본, name은 별칭을 우선한 표시값이다. OS 장치명은 변경하지 않는다.
- 임대가 없는 스피커의 connection은 BlueZ가 신호로 알린 실제 연결 상태를 보고하고, 5초 간격 점검에서 마지막 발행값과 다르면 speaker.updated를 발행한다. BlueZ가 세 번 연속 응답하지 않으면 disconnected로 보고한다. 보고에만 쓰며 이 값으로 연결·해제·재생을 시작하지 않는다. 임대 중에는 서비스가 연결한 결과가 있으면 그것을 우선한다.
- GET /v1/state는 연결되지 않은 등록 기기도 반환한다. 별칭은 재부팅과 어댑터 변경 후에도 유지한다. 이름 중복을 허용하고 모든 수정과 제거는 speaker_id로 처리한다. 이름 변경 시 speaker.updated를 발행하고 재생과 연결은 유지한다.
- 삭제는 스피커 전원이 꺼져 있어도 가능하다. 대상의 대기 작업·재연결·재생만 종료하고 해당 등록과 별칭을 제거한다. 저장 성공 후 speaker.removed를 발행한다. 지연 도착한 이벤트가 삭제된 등록을 되살리지 않도록 한다. 다른 스피커의 출력이나 공유 어댑터를 초기화하지 않는다.
- 선택한 OS 페어링 해제가 실패하면 등록 삭제 결과와 별도로 원인과 조치 방법을 반환한다. 남은 OS bond만으로 자동 재등록하지 않는다. 재등록은 사용자가 다시 추가한 경우에만 수행한다.

## 스피커 검색과 승인 경계

- 백그라운드 자동 검색은 제거했다. 사용자가 스피커 추가 등 즉시 검색(`POST /v1/scans`)을 요청할 때만 유휴 어댑터에서 최대 30초간 Classic 검색을 수행한다.
- 페어링·연결·버퍼링·재생·일시정지·정리 중인 어댑터는 건너뛴다. 재생 요청이 오면 서비스의 검색 세션을 먼저 양보한다. 다른 앱의 검색은 종료하지 않는다. 점유 중인 어댑터는 busy로 안내한다.
- 수동 검색(`POST /v1/scans`)에서는 A2DP Sink 또는 오디오 출력 기기로 추정할 근거가 있는 장치와 대상 유휴 어댑터에 이미 페어링된 A2DP Sink 스피커(`paired: true`)를 후보로 포함한다. 지원 여부가 불확실하면 미확인으로 표시한다. 사용자 승인 전에는 서비스 탐색을 위한 연결, Pair, Connect, 신뢰 설정 변경, 등록 저장, 출력 시작을 하지 않는다.
- API v1 호환성을 위해 PUT /v1/discovery는 유지하되 enabled 불리언만 검증하고 항상 false를 저장·반환한다. GET /v1/state와 WebSocket snapshot에 discovery_enabled(항상 false) 및 유효한 candidates를 포함한다. discovery.updated는 scan_id, candidate_id, device_key, adapter_id, name, address_suffix, capability, expires_in_s와 선택적 rssi, paired를 전달한다.
- 마지막 실제 관측 후 10분간 후보를 유지한다. 만료·취소·어댑터 제거 시 discovery.expired로 해당 scan_id와 candidate_id만 철회한다. 검색 종료 자체는 후보 만료가 아니다. 재시작 후 이전 후보는 무효다.
- 승인 후 POST /v1/pairings에서 후보 유효 기간, device_key와 임대 경로를 대조한다. 만료 또는 불일치 시 409로 거부하고 새 검색과 승인을 요구한다.

검증 시 점유 중 검색 차단, 검색 중 재생 우선, 후보 만료와 승인 경합, HA 단절을 재현한다. 승인 전 BlueZ Pair·Connect와 MPV 실행 횟수는 각각 0이어야 한다.

## 프록시 모드와 단일 실행 보장

프록시 한 대부터 동일한 규칙을 적용한다. 독립 SBC와 HA 앱은 각각 bridge_id를 가진 실행 노드다. 한 HA 관리자가 등록과 세션의 유일한 결정권자다. 최초 등록 시 controller_id를 고정하고 다른 관리자 등록은 거부한다. 관리자 교체는 기존 권한 폐기와 출력 종료를 확인한 뒤 명시적으로 수행한다. 분리된 HA 인스턴스나 타사 앱의 직접 재생은 보장 범위 밖이다.

### 기기와 경로

모든 프록시는 같은 HA가 등록 시 전달한 전용 비밀키로 정규화한 Bluetooth Classic 원격 주소 6바이트의 HMAC-SHA256을 계산해 device_key로 반환한다. 키는 관리자 단위로 영속 보관하고 검색 응답은 인증된 연결로만 보낸다. 원격 주소를 확인할 수 없으면 등록하지 않는다. 이름·RSSI·검색 임시 ID는 동일성 판정에 사용하지 않는다.

HA가 device_key마다 발급한 speaker_id(UUID)는 모든 경로에서 같다. route는 (bridge_id, adapter_id)다. 첫 버전은 프록시별 스피커당 한 어댑터를 선택한다. 다른 프록시에서 같은 기기를 추가하면 같은 ID에 로컬 페어링 경로만 추가한다. 불일치하는 ID 매핑은 409로 거부한다. speaker.added와 speaker.removed는 해당 경로 변경만 뜻한다.

### 임대 API와 실행 순서

| 요청 | 프록시의 처리 |
|---|---|
| POST /v1/leases | controller_id, device_key, speaker_id, bridge_id, adapter_id, generation, lease_id, request_id, purpose(pair 또는 playback)를 확인한다. 지정 경로의 용량과 기기 잠금을 원자적으로 확보하고 201과 active, ttl_s를 반환한다. 기존 활성 임대는 더 높은 세대로도 선점할 수 없다. |
| GET /v1/leases/{lease_id} | 현재 상태와 generation, 잔여 시간, 종료 확인 여부를 반환한다. 미확인은 종료로 해석하지 않는다. |
| PUT /v1/leases/{lease_id} | 동일 소유자·세대의 활성 임대만 갱신한다. 만료된 임대는 되살리지 않는다. |
| DELETE /v1/leases/{lease_id} | 인증된 요청의 device_key와 generation 쿼리를 임대와 대조한다. 생성 기록이 없을 때도 취소를 기록한다. 해당 세대를 영구 차단하고 대기·실행 작업을 종료한다. 정리 중에는 202, 출력과 연결 종료를 확인해야 released를 반환한다. 생성보다 취소가 먼저 도착해도 해당 세대를 차단한다. |

- 임대 ID는 HA가 전송 전에 생성한다. 프록시는 기기별 최고 generation과 종료 기록을 영속 저장한다. 승인 거절도 해당 임대 ID의 최종 결과로 기록해 지연된 동일 생성 요청이 나중에 승인되지 않게 한다. 같은 세대의 다른 임대, 낮은 세대, 다른 프록시용 요청을 거부한다. 세대 비교는 노드 내부 방어이며 노드 간 배타성은 HA의 단일 소유권 기록과 종료 확인으로 확보한다.
- 페어링과 모든 재생 명령에 lease_id, generation, request_id가 필요하다. pair는 선택한 후보만 허용한다. playback은 등록된 경로만 허용한다. 실행 직전과 비동기 연결 완료 후 다시 검증한다. 검색·부팅·재접속·OS 연결 신호만으로 Connect 또는 MPV 재생을 시작하지 않는다. 비소유 경로의 수동 유입 연결은 출력에 사용하지 않는다.
- 요청 실행 전에 (speaker_id, generation, request_id)와 요청 내용의 지문을 저장한다. 재전송은 기존 작업 또는 결과를 반환하고 내용 변경은 409로 거절한다. 재시작 후 실행 여부가 불명확하면 재실행 없이 unknown을 반환한다. 닫힌 세대의 상세 기록을 정리해도 최고 세대는 보존한다.
- 기본 임대는 15초, 갱신은 승인 직후부터 5초 간격이다. pair 작업, 연결 대기, 버퍼링, 재생과 일시정지 모두 포함한다. 로컬 단조 시계로 만료를 검사한다. 만료·취소·재시작 시 갱신을 차단하고 연결 시도, Agent, MPV와 해당 A2DP 링크를 정리한다. 자식 프로세스가 서비스 종료 후 남지 않도록 감시한다. 미확인 상태는 draining으로 유지한다. 평상시 정지와 자연 종료 후에도 임대를 반환한다.
- 경로 삭제는 임대 종료 후 수행한다. 삭제와 재등록 사이의 지연 요청은 route_id를 검사해 거부한다. 기기와 어댑터 단위로 잠그며 다른 스피커 출력은 유지한다.

## API v1 계약

이 문서의 발견·인증·임대·관리·API 절이 두 프로젝트의 통신 규격 원본이다. 기본 주소는 https://호스트:8787 이며 인증서 검증과 Bearer 토큰을 사용한다. 기본 설치는 아래 등록 절차에서 인증서를 확인해 고정한다. 별도 CA를 쓰는 구성도 허용한다. mDNS는 _bluadio._tcp.local. 에 bridge_id와 api_major만 광고한다. 발견만으로 인증하지 않는다.

| 메서드와 경로 | 결과 |
|---|---|
| DELETE /v1/session | 해당 토큰의 신규 요청과 갱신을 차단하고 소유 작업을 정리한 뒤 토큰 폐기 |
| GET /v1/state | bridge_id, api_major, service_version, deployment, capabilities, epoch, seq, adapters, speakers, discovery_enabled, candidates, leases, maintenance를 포함한 전체 상태 |
| POST /v1/scans | adapter_id 선택 가능, 생략 시 사용 가능한 전체 검색. 쓸 어댑터가 없으면 꺼진 어댑터를 최대 5초 동안 켠 뒤 검색하고 8초 안에 응답한다. scan_id 반환. 쓸 어댑터가 없으면 409 adapter_unavailable, 모두 사용 중이면 409 busy |
| GET /v1/scans/{scan_id} | 진행 상태와 discovery.updated 형식의 후보 목록 |
| DELETE /v1/scans/{scan_id} | 검색 취소 |
| POST /v1/pairings | scan_id, candidate_id, device_key, speaker_id, lease_id, generation, request_id, name_revision과 선택 항목 display_name을 받아 202와 job_id 반환 |
| GET /v1/pairings/{job_id} | pending, cancelled, succeeded와 speaker_id 및 route_id 또는 failed와 오류 코드 |
| DELETE /v1/pairings/{job_id} | 완료 전 취소. 완료와 경합하면 최종 상태 반환 |
| POST /v1/speakers/{speaker_id}/commands | lease_id, generation, request_id, command_seq, command, args를 받아 202 반환. 결과는 이벤트로 전달 |
| PATCH /v1/speakers/{speaker_id} | If-Match로 route_id를 확인하고 name_revision과 display_name 저장. null은 원래 이름으로 복원. 갱신된 상태 반환 |
| DELETE /v1/speakers/{speaker_id} | If-Match로 route_id를 확인 후 경로 제거. unpair=true일 때 Bluadio가 만든 bond만 해제 시도 |
| GET /v1/events | WebSocket 연결 후 첫 메시지는 전체 snapshot, 이후 변경 이벤트 |

명령은 switch_to(expected_active_id), connect, disconnect, play_url(url), pause, resume, stop, volume_set(volume 0~1), mute_set(muted), seek(position 초, 0.4.0에서 추가)이며 확장 명령은 M3과 M5에 정의한다. play_url은 기존 트랙을 교체한다. 명령은 위 영속 중복 방지 규칙을 따른다. 202는 접수만 뜻한다.

스피커 상태 필드는 bond_state(paired/missing/unknown), device_key, speaker_id, route_id, adapter_id, name_revision, name, display_name, device_name, connection(disconnected/connecting/connected), playback(idle/buffering/playing/paused), volume, muted, error_code, position과 duration(초, 모르면 null, 0.3.0에서 추가), seekable(이동할 수 있는 [시작, 끝] 초, 없으면 null, 0.4.0에서 추가)과 활성 작업의 lease_id, generation, command_seq(없으면 null)다. 이벤트는 epoch, seq, type, data를 담는다. speaker.added와 speaker.updated는 전체 스피커 상태, speaker.removed는 speaker_id와 route_id, command.finished는 request_id, speaker_id, lease_id, generation, command_seq, error_code(성공 시 null)를 전달한다. 재시작마다 epoch를 바꾸고 이벤트별 seq를 증가시킨다. 간격이 생기면 재구독하여 snapshot으로 교체한다.

401은 인증 실패, 404는 대상 없음, 409는 busy 또는 만료된 후보, 422는 잘못된 인자다. 비동기 오류는 pairing_rejected, unsupported_profile, timeout, sink_missing, playback_failed, disconnected 등으로 구분한다.

### 요청 결과와 순서

- 요청과 응답은 UTF-8 JSON이다. 오류는 error_code, retryable, request_id(있는 경우)를 반환한다. 403은 권한 부족, 412는 경로 불일치다. 재시도 가능 표시는 새 재생을 허가하지 않는다.
- request_id는 작업별 UUID다. 임대 생성, 페어링, 재생은 서로 다른 ID를 쓰며 같은 작업의 전송 재시도만 같은 ID를 쓴다. 중복 조회를 순번 검사보다 먼저 수행한다. GET /v1/requests/{request_id}는 동일 관리자에게 kind, status(pending/succeeded/failed/cancelled/unknown), job_id 또는 lease_id, error_code를 반환한다. 서명 URL은 포함하지 않는다. 실행 증거가 없는 404/unknown은 미실행 증거가 아니다.
- 같은 임대의 command_seq는 1부터 증가한다. 마지막 수락값 이하인 새 요청은 거부한다. stop이 먼저 도착하면 늦게 온 재생은 실행하지 않는다. 긴 연결 작업과 별도로 취소·갱신을 처리한다. stop, disconnect, switch_to, 자연 종료 및 최종 실패 시 draining으로 전환하고 해제 결과를 보관한다. command.finished는 명령 처리 결과이며 임대 해제 증거가 아니다.
- lease.updated는 device_key, speaker_id, lease_id, generation, purpose, adapter_id, status(active/draining/released), ttl_s를 보낸다. snapshot의 leases는 미종료 임대 목록이다. 종료는 GET 또는 DELETE 응답의 released로 확정한다. 생성 응답을 잃었을 때도 같은 ID로 취소할 수 있다. 생성 전 취소 시 해당 기기·세대·임대 ID에 종료 기록을 남긴다. 이전 세대의 취소는 최신 소유자에게 영향을 주지 않는다.
- 최초 snapshot은 GET /v1/state와 같은 구조이며 seq 시점까지의 상태를 담는다. 이후 변경을 유실 없이 이어 보낸다. 같은 epoch에서 중복 seq는 무시한다. 이벤트 누락 시 요청 결과와 임대 상태도 다시 조회한다.

### 등록과 변경의 복구

- pair 성공 시마다 해당 경로에 새 route_id(UUID)를 부여한다. 같은 요청의 재전송은 기존 결과를 반환한다. 한 프록시에서 어댑터를 바꿀 때는 기존 route_id를 If-Match에 넣고 새 페어링 성공 후 원자적으로 교체한다. 실패하면 기존 경로를 유지한다. playback 임대 생성에는 현재 route_id가 필요하다.
- 등록 직후 name_revision은 HA가 보낸 초기값을 쓴다. HA가 부여한 더 최신 값만 적용하고 같은 버전의 같은 내용은 성공으로 응답한다. 삭제된 route_id의 반복 삭제는 저장한 결과를 돌려준다. 이전 ID로 새 경로를 수정·삭제할 수 없다. OS bond 해제 결과는 unpair_status로 분리한다.
- 페어링의 취소·시간 초과·임대 종료가 저장과 경합하면 저장 전에는 미완료 작업을 취소하고 저장 후에는 성공 결과를 보존한다. HA가 취소를 선택한 신규 경로는 해당 route_id만 보상 삭제한다. 어댑터 교체가 이미 확정된 경우 새 경로를 유지하고 결과를 알린다.

## 운영과 검증

- systemd 사용자 서비스로 운영한다. PipeWire와 WirePlumber는 같은 사용자 세션, BlueZ는 시스템 버스를 사용한다. 헤드리스 부팅과 세션 권한을 확인한다.
- 토큰은 접근 권한을 제한한 파일에 보관한다. HA 미디어 주소와 관리자가 허용한 HTTP(S) 출처만 사용한다. 리디렉션과 재생목록 내부 요청에도 정책을 적용할 수 없으면 차단한다. 셸을 거치지 않고 서명 URL과 토큰을 로그·DB에 남기지 않는다.
- 자동 테스트는 가짜 BlueZ/MPV로 취소·중복·순서 역전·프로세스 장애를 재현하고 실제 MPV 무음 출력과 로컬 HTTP 음원으로 재생 종료까지 확인한다.
- 실기기 합격 기준은 Pi 재부팅 뒤 등록 유지, 전원이 꺼진 스피커의 시간 초과, 연결 대기 중 정지, 동명 스피커 구별, 출력 분리와 연결 단절 시 다른 출력 무음이다.

## SBC 설치와 제거

Raspberry Pi OS Lite와 Debian 계열 ARM64 SBC를 우선 대상으로 한다. 같은 OS의 x86_64(amd64) PC와 가상 머신도 지원한다. Wi-Fi 또는 유선 LAN으로 명령과 음원을 받고 내장 Bluetooth 또는 USB 동글로 A2DP를 송신한다. SBC에서 HA의 음원 URL에 직접 접근할 수 있어야 한다.

- 원터치 설치는 단일 명령으로 OS·권한·BlueZ·오디오 세션을 점검하고 검증된 고정 버전과 격리 환경, 사용자 서비스를 구성한다. 기존 세션과 충돌하지 않게 하며 기존 무인 부팅 환경을 사용한다. 추가 설정이 필요한 경우 아래 정책을 따른다. 관리자 권한은 설치에 한정한다.
- 설치기는 API 응답, mDNS 광고, 어댑터와 오디오 상태를 검사하고 주소·인증서 지문·일회용 코드를 표시한다. 어댑터가 없으면 동글 연결을 안내하며 대기한다. 재실행은 ID와 설정을 보존하고 중복 설치를 피한다. 실패 시 이번 변경만 되돌린다.
- 단일 제거 명령으로 광고·프로세스·자동 시작·전용 프로그램과 인증을 정리한다. 기본 제거 시 전용 설정과 등록 DB도 정리하며 보존 옵션을 제공한다. 공유 패키지와 기존 OS bond는 유지한다.

## 발견과 인증

사용 가능한 LAN 인터페이스에 mDNS를 광고하고 주소 변경 시 갱신한다. HA에서 발견한 장치를 선택하거나 주소를 입력한다. 사용자가 설치 화면과 인증서 지문을 대조한 뒤 확인한 인증서로만 POST /v1/enroll에 코드를 보낸다. 이 경로는 최초 등록 및 로컬 코드로 승인한 재인증용으로 Bearer 인증에서 제외한다. 10분 만료, 시도 횟수 제한, 일회용 코드 폐기와 로컬 재발급을 지원한다. 요청은 code, controller_id, device_key_secret, media_origins를 담는다. 성공 시 bridge_id, api_major, token, scopes를 반환한다. 일반 제어와 업데이트 권한을 분리하고 업데이트 권한은 설치 장치에서 허용한 경우에만 부여한다. 지문 변경 시 자동 신뢰하지 않는다.

### 미디어 전달과 복구

- HA가 허용한 media_origins는 스킴·호스트·포트 단위로 비교한다. 변경은 인증된 관리자만 PUT /v1/media-origins로 수행한다. HA가 원본 URL을 발급하고 프록시가 직접 가져온다. 서비스 토큰을 미디어 서버로 전송하지 않는다. 출처를 검증하는 다운로드 계층을 거쳐 MPV에 오디오를 전달한다. 임의 파일·외부 프로토콜과 검증되지 않은 재생목록은 차단한다.
- play_url의 args는 url, volume(0~1), muted를 포함한다. 첫 프레임 전에 목표 노드와 MPV 소프트웨어 볼륨을 적용하며 시스템 전체 볼륨을 바꾸지 않는다. 대상이 사라지면 출력 이동을 차단하고 sink_missing으로 종료한다. 노드 고정이 검증되지 않은 백엔드는 재생을 허용하지 않는다. MPV 자식 프로세스의 PipeWire 스트림에 node.dont-fallback=true, node.dont-reconnect=true, node.dont-move=true, node.follow-default-target=false를 적용하고 실제 링크를 대조한다. 전역 설정은 변경하지 않는다.
- 정책 거부는 origin_denied, 음원 인증 만료는 media_unauthorized, 형식 오류는 unsupported_media, bond 유실은 bond_missing으로 구분한다. URL 인증 실패를 HA 제어 토큰 오류로 처리하지 않는다. 파일 종료·접속 중 정지·소스 오류 모두 동일한 임대 정리 절차를 거친다.
- 로컬 revoke는 토큰과 진행 중인 등록 코드를 폐기하고 갱신을 차단한다. 발급했던 임대는 종료 확인 전까지 격리한다. 같은 관리자 재인증 시 기존 키와 등록을 대조한다. --keep-data 복원은 재인증과 기존 device_key 대조가 끝날 때까지 재생하지 않는다. 관리자 변경 시 기존 매핑을 다른 관리자의 키로 자동 덮어쓰지 않는다.
- SBC 제거는 신규 임대를 막고 출력과 연결이 종료됐는지 확인한 다음 서비스와 파일을 정리한다. HA에 오프라인 경로가 남을 수 있으므로 정상 제거는 HA의 프록시 제거 후 SBC 제거 순서를 안내한다. HA에 접속할 수 없어도 로컬 제거가 가능해야 한다.

## 내장 Bluetooth와 USB 동글

- adapters는 adapter_id, name, transport(onboard/usb/unknown), available, capacity, active_speaker_ids를 제공한다. 컨트롤러 주소에 영속 ID를 매핑한다. hci 번호는 식별자로 쓰지 않는다. 변경 시 adapter.updated를 발행한다. BLE 전용은 제외 사유를 표시한다. error_code는 꺼진 어댑터면 powered_off, Classic 지원을 확인하지 못했으면 classic_unconfirmed다.
- 쓸 수 있는 어댑터가 하나도 없으면 서비스가 시작 후 꺼진 어댑터를 켠다. 실패하면 약 1분 동안 최대 6번 시도한다. 한 번 켜진 어댑터를 사용자가 끄면 그대로 두고, 요청받은 검색에 쓸 어댑터가 없을 때만 다시 켠다. 서비스가 어댑터를 끄지는 않는다. rfkill 소프트웨어 차단은 권한이 필요해 한 줄 설치 스크립트가 푼다(2026-12-30 소유자 요청).
- 여러 어댑터에서 발견한 동일 기기는 검색 방식과 무관하게 device_key로 묶고 경로별 candidate_id를 제공한다. 모든 프록시가 동일한 원격 주소에 HA가 부여한 동일 speaker_id를 사용한다. 경로 변경은 확인 후 재페어링하며 ID를 유지한다. 동글 제거 시 해당 출력만 중지하고 재삽입 시 등록을 복구한다.
- 기본 capacity는 어댑터당 1이다. 내장에 A, 동글에 B를 연결하면 독립 MPV와 출력 노드에서 동시 재생하는 것이 목표다. 같은 음원도 시간 동기화는 보장하지 않는다.
- 용량이 부족하면 A를 정지한 뒤 B를 선택한다. 기존 소유자의 임대로 보낸 switch_to 명령은 args.expected_active_id가 현재 점유자와 일치할 때만 기존 출력을 정지·해제한다. 새 대상 연결은 기존 임대 종료 확인 후 새 대상의 임대로만 허용한다. 경합 시 409를 반환한다. 이후 play_url로 재생한다.
- 한 어댑터의 다중 출력은 기본 비활성이다. 두 A2DP 링크, 독립 볼륨과 라우팅, 장시간 재생, 2.4GHz Wi-Fi 부하와 한쪽 전원 차단을 실측한 조합에서만 capacity를 확대한다. 불안정하면 선택 재생으로 복귀한다.

## 배포 경계와 향후 Home Assistant 앱

동일한 Python 실행 파일과 API v1을 사용한다. 코어는 실행 환경에서 설정·데이터·소켓 경로와 BlueZ, 오디오 백엔드를 주입받는다. 설치기, systemd, Supervisor에 직접 의존하지 않는다.

| 항목 | 독립 SBC | 향후 HA 앱(애드온) |
|---|---|---|
| 실행·제거 | 단일 명령과 systemd 사용자 서비스 | 앱 이미지와 Supervisor 수명주기, 포그라운드 실행 |
| 영속 상태 | 전용 데이터 디렉터리 | 앱의 /data에 ID·설정·인증 저장, 복원 시 OS bond 별도 확인 |
| 등록 | mDNS 또는 수동 주소, 설치 화면 | Supervisor discovery 지원 검토, 수동 주소 대체, 앱 설정 화면에서 코드 발급 |
| 출력 | SBC의 BlueZ와 PipeWire | HA 호스트의 BlueZ 및 제공되는 오디오 경로에 접근하는 어댑터 구현 |

앱은 HACS 통합과 별도 배포한다. 앱 안에서 호스트 패키지를 설치하거나 두 번째 bluetoothd를 시작하지 않는다. 최소 권한으로 시스템 D-Bus, 페어링 Agent, 내장 및 USB 어댑터 선택, A2DP 출력 지정, 기존 HA Bluetooth 작업과의 공존을 실측해야 한다. 호스트 기본 출력만 보이거나 독점 접근이 필요한 경우 해당 구성의 직접 송신 지원을 보류하고 외부 SBC 연결을 유지한다. HA 앱 설치 없이도 전체 SBC 기능이 동작해야 한다.

인수 시험은 깨끗한 OS 설치·재설치·재부팅·제거, Wi-Fi/LAN 전환, 내장 단독·동글 단독·병용, 앱 재시작과 외부 SBC 동시 등록을 포함한다.


## 기본 설치의 변경 범위

Docker 없이 사용자 권한으로 운영한다. 아래는 설치기 인터페이스 계약이다.

| 작업 | 계약 |
|---|---|
| install | 배포용 설치 파일을 한 번 실행한다. 사전 검사 결과와 변경 경로를 표시한다. 전용 런타임과 Python 의존성, MPV를 검증된 사용자 전용 번들로 배포한다. 지원되지 않는 OS/ABI는 변경 전에 중단한다. |
| uninstall | 설치된 bluadio uninstall 한 번으로 서비스 중지·비활성화, 소유한 유닛과 전용 파일·토큰·기본 데이터 제거를 수행한다. --keep-data는 인증 비밀을 제외한 설정과 등록 정보를 남긴다. |
| doctor | 변경 없이 권한·세션·오디오·네트워크·자동 시작 조건을 확인한다. |

- 기본 쓰기 범위는 사용자 XDG 데이터·설정·상태·캐시·런타임 경로의 bluadio 하위, 사용자 systemd의 bluadio.service와 활성화 링크, 사용자 bin의 전용 실행 링크다. 기존 파일과 충돌하면 덮어쓰지 않는다. 설치 내역으로 소유권을 확인하고 무관한 파일과 사용자가 수정한 파일은 보존한다.
- 필수 패키지는 한 줄 설치 스크립트가 사용자의 동의를 받아 설치한다(2026-12-30 소유자 결정). 제거할 때는 남긴다. 번들의 install은 패키지를 설치하지 않는다.
- 동의 없는 apt 변경, 전역 pip, Docker 설치, 방화벽·그룹·기본 오디오 출력·BlueZ 설정 수정과 공유 데몬 재시작을 하지 않는다. BlueZ, PipeWire, WirePlumber, Bluetooth 오디오 플러그인 또는 권한이 없으면 필요한 항목을 안내하고 중단한다. 최소 OS용 의존성 설치는 별도 선택 절차로 분리한다.
- 설치 경로의 폴더는 사용자 본인만 바꿀 수 있어야 한다. 사용자와 이름이 같고 구성원이 본인뿐인 기본 그룹의 쓰기 권한은 안전한 것으로 본다. 접근 제어 목록(ACL)이 있으면 제외한다. 그 밖의 그룹·전체 쓰기 권한은 동의를 받아 거두고, 소유자가 다르면 명령만 안내한다.
- 사용자 서비스의 무인 부팅에 linger가 필요하면 기존 값을 확인하고 별도 동의가 있을 때만 변경한다. 다른 사용자 서비스에도 영향을 주므로 제거 시 원복 가능 여부를 확인하고 공유 중이면 유지 사유를 알린다.
- 실제 페어링은 OS에 기록된다. 명시적 해제를 선택한 경우에만 서비스가 새로 만든 bond를 해제한다. 제거 결과에 남은 기록과 수동 설치한 패키지를 구분해 표시한다.
- 검증 시 설치 전후와 제거 후의 패키지, 활성 서비스, 기본 출력, 기존 페어링 및 사용자 파일 목록을 비교한다. 중간 실패와 두 번째 제거도 시험한다.

## 관리 화면과 업데이트

첫 버전은 상주 백그라운드 서비스와 인증된 API로 운영한다. 별도 웹 관리 페이지나 관리자 포트를 열지 않는다. 여러 프록시를 한곳에서 관리하고, 이중 등록이나 임대 우회를 막기 위해 사용자 조작은 HA에 모은다. HA 없이 초기 연결과 장애 복구가 가능하도록 설치 완료 화면과 로컬 명령을 제공한다. 독립 웹 UI는 HA 없는 운영 수요가 생길 때 재검토한다.

bluadio status는 버전·주소·연결 상태, bluadio enroll은 지문과 새 등록 코드, bluadio revoke는 로컬 권한 폐기, bluadio doctor는 진단, bluadio update는 업데이트, bluadio rollback은 이전 정상 버전 복구를 담당한다.

scan, speakers, pair, connect, test, play, stop, remove는 HA 없이 스피커를 확인하는 로컬 명령이다(2026-12-30 소유자 결정). 다음을 지킨다.

- control.sock으로만 받는다. 이 소켓은 서비스 계정만 열 수 있는 폴더에 있다. 네트워크 API에는 추가하지 않는다.
- 어댑터 하나를 HA 임대와 로컬 명령이 함께 쓰지 않는다. 나중에 온 쪽이 busy를 받는다. 로컬 명령은 HA의 재생을 멈추거나 임대를 빼앗지 않는다.
- 임대, 세대, 등록 경로, 요청 기록을 만들거나 바꾸지 않는다. 거절된 HA 요청의 세대도 소모하지 않는다.
- 명령을 실행한 터미널이 닫히면 재생과 연결을 끝낸다. 명령 전에 연결돼 있던 스피커는 연결을 유지한다. 연결이 끊긴 것을 확인할 때까지 정리를 반복하고 그동안 그 어댑터를 쓰지 않는다. 페어링이나 연결 요청의 결과를 모르면 서비스를 다시 시작할 때까지 쓰지 않는다.
- play는 사용자가 입력한 파일이나 주소만 연다. 다른 출처로의 리디렉션은 거부한다. HA 재생에 쓰는 허용 출처 목록은 바꾸지 않는다.
- HA에 등록된 스피커의 페어링은 remove로 지우지 않는다. HA에서 먼저 제거하도록 안내한다.

logs, monitor, history, debug는 읽기 전용이다. Bluetooth 주소는 마지막 두 자리만 보인다. debug에는 스피커 이름도 넣지 않는다.

로컬 doctor와 debug의 a2dp_delay는 BlueZ 송신용 MediaTransport1별로 최초 관측값과 현재 Delay를 ms로 표시한다. 속성을 한 번이라도 관측하면 available, 아니면 unknown이다. 0은 유효하며 속성이 무효화되면 현재값은 null이다. monitor는 새 관측과 변경을 알린다. 변경 이력은 전송별 최근 16건, 종료된 전송은 최근 4개만 메모리에 둔다. 실제 음향 지연을 추정하거나 재생 시점을 바꾸지 않는다. API v1의 연결된 Bluetooth 스피커 상태와 speaker.updated에는 선택 필드 `a2dp_delay`로 `reporting`(available 또는 unknown), `current_ms`(숫자 또는 null)만 전달한다. 전송이 사라지면 필드를 생략한다. 기기 경로와 주소, 이력은 전송하지 않는다.

| 관리 API | 계약 |
|---|---|
| GET /v1/update | installed_version, deployment, latest_version, supported_api_majors(대상 버전 기준), release_url, request_id, status(idle/pending/installing/succeeded/rolled_back/failed), error_code, checked_at(마지막으로 성공한 확인의 UTC 시각, 없으면 null), check_error(마지막 확인의 실패 코드, 성공하면 null) |
| POST /v1/update/check | 빈 객체를 받아 배포 목록을 즉시 확인하고 GET /v1/update와 같은 내용을 200으로 반환한다. 최대 30초가 걸린다. 확인 실패는 check_error로 알리고 이전 결과를 유지한다. 동시에 온 요청은 한 번의 확인을 공유하며, 업데이트 중에는 확인하지 않고 현재 내용을 반환한다. |
| POST /v1/update | 독립 설치에서 등록된 관리자이고 self_update 기능이 있을 때만 version, request_id로 작업을 접수하고 202와 request_id를 반환한다. 요청자가 URL·명령·파일 경로를 지정할 수 없다. |

1. 기본은 새 버전 알림 후 사용자 선택 설치다. HA와 CLI는 동일한 사용자 권한 업데이트 도구를 호출한다. 고정된 공식 배포처의 서명된 릴리스 목록과 파일 해시, CPU·OS·API·저장 공간을 검사한다. 검증 실패 시 현 버전을 유지한다.
2. 업데이트 잠금과 임대 발급을 같은 임계 구역에서 처리한다. 페어링·재생·일시정지·정리 중이면 busy를 반환하고 중단하지 않는다. 유지보수 중 새 임대는 거부한다. HA는 한 번에 한 프록시씩 처리한다.
3. 별도 사용자 프로세스가 새 버전을 다른 디렉터리에 준비한다. 설정과 DB를 백업하고 실행 경로를 원자적으로 전환한 뒤 재시작한다. 브리지 ID, 관리자 키, 인증서, 등록과 이름을 유지한다. API, DB, 관리자 인증 및 장치 조회 상태를 검사한다. 실패하면 이전 실행 파일과 호환 데이터를 복구한다. 세대 상한·종료 기록·중복 방지 기록은 되돌리지 않는다.
4. 작업 ID와 결과를 재시작 너머로 보존한다. 동일 요청은 새 설치를 시작하지 않는다. 전원 차단 후에도 전환 기록으로 복구하고 불확실한 임대가 있으면 재생을 차단한다. 앱 배포판은 자체 업데이트를 끄고 Supervisor가 이미지를 관리한다.

검증은 변조된 파일, 용량 부족, 동시 업데이트 및 임대 요청, 전환 중 전원 차단, 상태 검사 실패와 복구, 구버전 요청 재전송을 포함한다. 프록시 세 대에서 동일 기기 검색 시 등록 키가 같고 임대 없는 연결·재생 호출이 0회인지 계측한다.

## GitHub 운영과 배포 설계

[chirp의 서비스 릴리스](https://github.com/eigger/chirp/tree/8bee4f791cb1432439fe4084de0f9e5b8a6f1258/.github/workflows)에서 설치용 압축 파일과 체크섬 배포 방식을, [blesession의 Python CI](https://github.com/eigger/blesession/tree/f915916f0e8c90a831f8f00e8e73c248ade8ca95/.github/workflows)에서 린트·최소 의존성·빌드 검증 분리를 참고한다. 첫 배포 채널은 GitHub Releases다. PyPI와 컨테이너 레지스트리 공개는 별도 결정 사항이다.

### 자동화와 산출물

| 파일 | 실행 조건과 책임 |
|---|---|
| .github/workflows/ci.yml | PR, 실제 기본 브랜치 push, 수동, 주간 실행. Ruff 검사·포맷, mypy, pytest, 지원 Python 하한과 최신 지원 조합, 최소 의존성, pip check와 wheel 설치 시험 |
| .github/workflows/audio.yml | PR·기본 브랜치·수동. 격리된 D-Bus, PipeWire와 가짜 출력에서 B05·B06 검증. 전용 장치 작업은 신뢰한 커밋만 수동 실행하며 공개 PR 코드를 직접 실행하지 않는다. |
| .github/workflows/release.yml | GitHub에서 릴리스를 게시하면 시작한다. 태그가 main의 커밋인지, 패키지 버전과 맞는지 확인하고 번들 생성·설치 시험, 보호된 서명, 파일 첨부를 분리한다. 태그를 비우고 수동 실행하면 시험 빌드만 한다. |
| .github/dependabot.yml | GitHub Actions와 Python 의존성을 주 단위로 확인한다. 런타임 변경은 실제 설치와 오디오 회귀 검사를 거친다. |
| .github/workflows/dependabot-auto-merge.yml | main 대상 Dependabot PR의 patch·minor 갱신만 필수 검사 통과 후 스쿼시 병합을 예약한다. PR 코드를 내려받거나 실행하지 않는다. |

첫 베타(vX.Y.ZbN)는 소유자 결정에 따라 서명 없이 GitHub prerelease로 낸다. 압축 파일, SHA256SUMS와 install.sh를 제공하고 trust.json을 넣지 않으므로 self_update를 알리지 않는다. 아래 서명 요건은 정식 버전부터 적용한다.

버전 원본은 pyproject.toml이다. 태그 vX.Y.Z와 프로그램이 보고하는 service_version은 접두어 v를 제외하고 일치한다. 사용자 파일은 install.sh, bluadio-X.Y.Z-linux-arm64.tar.gz, bluadio-X.Y.Z-linux-x86_64.tar.gz, SHA256SUMS, release.json 및 release.json.sig로 구성한다. 두 아키텍처를 각각의 실행기에서 빌드하고 시험한 뒤 tools/combine.py가 한 release.json으로 묶는다. 하나라도 실패하면 아무것도 첨부하지 않는다. 배포 대상은 검증된 OS·ABI 조합만 추가한다. 런타임·MPV 및 라이브러리의 재배포 조건, 소스 제공 의무와 고지를 검토해 번들에 반영한다. 허용되지 않는 파일은 배포하지 않는다.

release.json에 버전, 대상 OS·아키텍처·ABI, 지원 API, 자산명과 크기·SHA-256을 기록한다. 설치기는 사전 신뢰된 공개키로 서명과 자산 해시를 검증한 후에만 압축을 푼다. 첫 설치기의 출처와 서명 검증 경로, 키 교체와 폐기 절차를 별도로 문서화한다. 같은 다운로드 위치의 체크섬만으로 출처를 신뢰하지 않는다. 서명 키는 빌드 job과 번들에 포함하지 않는다.

- 키는 소유자가 자기 컴퓨터에서 tools/new-key.sh로 한 번 만든다. 개인키는 ~/.config/bluadio-release/signing.key와 GitHub의 release 환경 비밀(RELEASE_KEY)에만 둔다. 소유자는 별도 오프라인 사본을 보관한다. 공개키와 업데이트 주소는 tools/trust.json으로 커밋한다.
- release 환경은 main만 허용한다. 소유자 결정으로 실행마다 받던 승인은 없앴다(2026-12-30). 워크플로를 실행할 수 있으면 서명까지 진행된다. 서명 작업은 tools/sign_release.py로 파일 목록, 태그, 체크섬, 각 프로그램의 CPU 종류와 install.sh가 커밋의 원본과 같은지 확인한 뒤 서명한다. 외부 패키지를 설치하거나 빌드한 프로그램을 실행하지 않는다. 첨부 작업은 키 없이 공개키로 다시 확인한다. 서명은 main에 있는 태그 커밋을 이 저장소의 워크플로가 빌드했다는 뜻이다. 빌드 환경이 침해돼 프로그램 자체가 바뀐 경우는 서명 작업에서 알아낼 수 없다. GitHub 기본값에서는 관리자가 환경 규칙을 건너뛸 수 있으므로 release 환경 설정에서 Allow administrators to bypass를 끈다.
- 배포는 릴리스 게시로 시작한다(2026-12-30, 소유자 결정). release 이벤트는 태그에서 실행되므로 키를 쓸 수 없다. 이 이벤트는 릴리스를 prerelease로 돌려 releases/latest가 이전 버전을 가리키게 하고, main에서 같은 워크플로를 시작하는 일만 한다. 서명한 파일을 모두 첨부한 뒤에 최신 정식판으로 바꾼다. 게시할 때 prerelease로 지정하면 처음부터 공백이 없다. 지정하지 않으면 시작 작업이 돌 때까지 새 설치와 업데이트 확인이 실패한다. 이후 단계에서 실패하면 prerelease로 남아 기존 설치와 업데이트에 영향이 없다. 실패한 작업을 다시 실행하거나 main에서 태그를 지정해 수동 실행하면 이어진다. 파일이 모두 첨부된 릴리스는 다시 실행해도 바꾸지 않는다(tools/release_ready.sh). 태그 이후 main의 워크플로 파일이 바뀌었으면 GitHub가 GITHUB_TOKEN의 릴리스 수정을 거절하므로 새 버전으로 낸다. 더 높은 버전이 이미 최신이면 최신 표시를 가져오지 않는다. 릴리스 설명이 비어 있으면 저장소의 릴리스 노트를 넣는다.
- 정식 빌드에만 trust.json을 넣는다. 업데이트 주소는 releases/latest/download이고, 첨부하는 install.sh는 자기 버전의 주소를 쓴다.
- release.json의 glibc는 빌드한 시스템의 버전으로 적는다. 그보다 오래된 시스템은 설치와 업데이트를 거절한다.
- 키가 유출되면 release 환경의 비밀을 지우고 새 서명을 멈춘다. 새 키를 추가한 버전을 기존 키로 배포하면 공격자도 같은 일을 할 수 있으므로, 새 키로 만든 설치 스크립트를 공지하고 재설치를 안내한다. 키를 잃어버린 경우도 재설치가 필요하다.

사용자에게 안내하는 주소는 main의 install.sh 하나로 고정한다. 이 스크립트는 releases/latest의 정식판, 없으면 가장 최근 베타를 찾아 그 릴리스의 install.sh를 실행하는 일만 한다. main 변경이 새 설치에 바로 적용되므로 검증과 설치 규칙을 넣지 않는다.

릴리스에 첨부하는 install.sh는 tools/install.sh를 원본으로 하고 tools/installer.py가 그 버전의 배포 주소와 trust.json의 공개키를 넣는다. 서명 없는 베타에는 공개키 대신 그 버전의 아키텍처별 파일에 대한 크기와 SHA-256을 넣는다. 이 방식은 베타에만 허용한다. prerelease는 releases/latest로 열리지 않아 GitHub API 목록에서 찾는다. 스크립트는 jq 없이 읽으므로 release.json은 json.dumps가 만드는 형태로 쓰고 문자열에 이스케이프나 중괄호를 넣지 않는다. 값을 넣지 않은 원본은 공개 릴리스가 없다고 알리고 끝난다. 스크립트는 서명 또는 고정 해시를 확인하고 번들의 install이나 uninstall을 호출하는 역할만 한다. 설치 규칙은 번들에 둔다. 질문은 /dev/tty에서 읽는다. 전체를 받기 전에는 아무 명령도 실행하지 않는다. 필수 패키지가 없으면 목록을 보여 주고 터미널에서 동의를 받은 경우에만 sudo apt-get으로 설치한다. 다른 패키지를 제거해야 하면 멈춘다(--no-remove). 추천 패키지는 설치하지 않는다. 터미널이 없으면 명령만 표시한다. 블루투스가 rfkill로 차단돼 있으면 번들을 설치하기 직전에 묻지 않고 풀고, 권한이 없을 때만 sudo로 해당 soft 파일 하나를 쓴다. 풀지 못해도 설치는 계속한다. 그 밖의 작업에는 sudo를 쓰지 않는다. 지원하지 않는 시스템에 패키지를 설치하지 않도록 CPU, 서명과 glibc를 먼저 확인한다. 서명 확인에 필요한 openssl만 예외로 먼저 물어본다. 첫 설치의 신뢰는 GitHub HTTPS로 받은 스크립트에서 시작하고, 이후 업데이트는 번들에 든 키로 확인한다.

### README와 운영 자료

README.md(영문)와 README.ko.md(한국어)의 순서와 기능 범위를 일치시킨다. 첫 화면에는 한 줄 소개, 언어 전환, 실제 Release·CI·License 배지, 신호 흐름, 지원 OS와 첫 실행을 둔다. 이어서 단일 명령 설치, OS 변경 범위, 사전 진단, HA 등록과 HACS 상대 링크, 문제 해결, 업데이트·롤백, 재인증, 제거를 제공한다. 미발행 PyPI·Docker 배지를 표시하지 않는다.

CONTRIBUTING.md는 로컬 개발과 가상 오디오 시험, SECURITY.md는 비공개 신고와 지원 버전, CHANGELOG.md는 사용자 변경과 마이그레이션을 설명한다. LICENSE와 제3자 고지, GitHub 소개·topics, 이슈 및 PR 양식도 배포 구성에 포함한다.

### 변경 관리와 배포 원칙

실제 GitHub 원격, 기본 브랜치, 공개 범위, 라이선스와 권한은 저장소 정보와 소유자의 결정으로 확정한다. 프로젝트별 버전은 독립적인 SemVer를 사용한다. 프로토콜과 호환되는 기능은 minor, 수정은 patch, 호환성을 깨는 변경은 major로 구분한다. 프로토콜 주 버전과 프로그램 버전을 별도로 기록한다.

- 기능별 브랜치와 PR에 사용자 영향, 연결된 이슈, 상대 저장소의 호환 커밋, 테스트 결과와 복구 방법을 남긴다. 기본 브랜치에 필요한 검사를 지정하고 실제 상태 검사 이름으로 확인한다. 의존성·표준 갱신은 기능 PR과 분리한다.
- 검증은 읽기 전용이고 외부 PR에 서명 키와 배포 토큰을 제공하지 않는다. checkout 자격 증명은 남기지 않는다. 외부 액션은 검토한 전체 SHA로 고정하고 버전을 주석에 기록한다. 쓰기 권한은 해당 업데이트·릴리스 작업에만 준다. 검증에 시간 제한과 중복 실행 취소를 적용하되 배포 중인 작업을 자동 취소하지 않는다.
- 버그 신고 양식은 두 제품 버전, API 주 버전, OS·어댑터, 재현 순서, 기대·실제 결과, 가린 진단 정보를 받는다. 보안 신고는 비공개 경로를 안내한다. 기기 주소, 지문, 토큰, 등록 코드와 서명 URL을 이슈나 CI 로그에 올리지 않는다.
- 릴리스 기록에는 양쪽 태그와 전체 SHA, 지원 API 범위, 시험 환경, 산출물 해시, 알려진 제한, 이전 버전 복귀 방법을 남긴다. 실패한 검사는 공개 성공으로 표시하지 않는다. 공개한 태그는 이동하거나 재사용하지 않는다.
- 첫 공동 출시는 양쪽 후보의 설치·연동 확인 후 독립 서비스를 먼저 공개하고 HACS 통합을 이어서 공개한다. 이후 API 전환은 구·신 API를 동시에 읽는 통합을 먼저 보급한 뒤 서비스와 구버전 지원 종료를 차례로 진행한다. 사용자 공지는 두 배포 경로의 실제 설치를 확인한 뒤에 한다.

## 두 프로젝트 공동 인수 시험

서비스의 API v1 계약을 기준으로 두 저장소에서 동일한 입력과 기대 결과를 시험한다. 아래는 구현 전 검증 계획이다. 가짜 전송 계층만 통과한 항목은 실기기 결과와 분리한다.

| ID | 시나리오 | 통과 조건 |
|---|---|---|
| B01 | 같은 기기를 세 프록시가 발견하고 두 화면에서 승인 | 제안·첫 등록·엔티티 각 하나, 승인 전 연결 0회 |
| B02 | 페어링 또는 연결이 15초를 넘고 갱신 응답 유실 | 갱신 성공 시 작업 유지, 만료 시 정리, 미확인 전환 0회 |
| B03 | 생성 전 취소, 명령 응답 유실, 재부팅, 늦은 재생 명령 | 정지한 곡이 살아나지 않고 요청당 MPV 실행 최대 1회 |
| B04 | 동명 기기, 오프라인 이름 변경, 삭제·재등록 뒤 과거 삭제 도착 | 새 경로·최신 이름·다른 스피커 재생 유지 |
| B05 | 내장과 USB 동시 출력 중 한 동글 제거 | 무관한 출력 유지, 기본 출력 유출 0회, 같은 기기의 중복 출력 0회 |
| B06 | 미디어 출처 거부, 짧은 TTS, 종료 직후 두 번째 요청 | 잘못된 재인증과 중복 알림 없음, 종료 후 점유 해제 |
| B07 | 업데이트 실패와 롤백, 제거·재설치 | 자격 증명 재검증, 구세대 명령 차단, 시스템 설정과 기존 bond 보존 |
| B08 | 프록시 오프라인·분실, HA 재로드와 토큰 폐기 | 임의 인계 없음, 다른 프록시 사용 가능, 격리된 장치의 무단 복귀 차단 |

### S1 전송 형식 보충

[예시](tests/fixtures/v1.json)의 http 항목은 독립적인 요청·응답 예다. 인증 값은 자리표시자다. device_key는 소문자 64자리 hex, device_key_secret은 32바이트의 표준 Base64로 전송한다. scopes는 control과 선택적인 update 문자열 배열이다. If-Match는 큰따옴표로 감싼 route_id다. snapshot도 이벤트 봉투를 사용하고 data에 전체 상태를 담는다. gap은 재구독 시험용이다. 임대 상태는 status, 종료 확인은 termination_confirmed로 표시한다. 204에는 본문이 없다.

### S2 등록과 검색 설정

최초 설치에서 개인 키와 인증서를 사용자 전용 경로에 함께 생성한다. HA가 대조하는 지문은 DER 인증서의 SHA-256 소문자 hex다. 첫 등록에서 HA가 지문을 미리 표시하고 사용자가 설치 화면과 대조한 뒤 코드만 입력하는 흐름을 목표로 한다. 현행 수동 지문 입력도 지원한다. 재시작과 일반 업데이트에서 같은 인증서를 유지한다. 인증서가 사라지거나 바뀌면 기존 신뢰를 임의로 교체하지 않는다. 로컬 등록 코드는 재시작 시 폐기한다. 원격 세션 삭제는 새 로컬 등록 코드를 유지한다.

API v1 호환성을 위해 PUT /v1/discovery는 enabled 불리언을 검증한 뒤 항상 false를 저장하고 `{"enabled": false}`를 반환한다. GET /v1/state와 snapshot의 discovery_enabled는 항상 false다.

### S3 임대와 중단 복구

- HA가 기기마다 하나의 소유 경로를 먼저 기록하고, 이전 경로의 종료 확인을 받은 뒤에만 새 경로를 고른다. 프록시는 자기 노드에 실제로 도착한 요청만 판정한다. 같은 관리자 키의 HMAC으로 기기를 식별하며 어댑터는 컨트롤러 주소에서 파생한 불투명 ID로 구분한다. HA는 hci 번호와 무관하게 이 ID를 그대로 반환한다.
- 등록된 경로와 미종료 작업을 찾기 위한 원격 주소는 사용자 전용 SQLite 안에서만 사용한다. 상태·이벤트에 전체 주소와 등록 비밀을 싣지 않는다. API 요청 지문에는 인자를 포함하되 서명 URL 원문은 저장하지 않는다. 설정 보존 제거 시 관리자와 키 조합의 검증값을 유지하므로 원래 관리자 키로 재인증해야 한다.
- 연결·페어링 호출 직전에 현재 부팅 ID와 임대를 기록한다. D-Bus 응답을 확인하지 못한 채 서비스가 재시작하거나 취소가 겹치면 같은 부팅에서 즉시 인계하지 않는다. GET /v1/leases/{lease_id}에서 draining과 termination_confirmed=false를 구분한다. 일시적으로 연결이 없다는 신호만으로 미확인 작업을 해제하지 않는다. 프록시의 실제 재부팅 후에도 출력·연결 정리 확인이 필요하다.
- 생성 기록 없는 DELETE /v1/leases/{lease_id}에는 등록 경로를 추정해서 채우지 않는다. 해당 ID와 기기 세대를 차단하고 확인 가능한 필드만 돌려준다. 다른 임대를 종료했다는 증거로 사용할 수 없다.
- BlueZ 호출의 기준은 [Adapter API](https://bluez.readthedocs.io/en/latest/adapter-api/), [Device API](https://bluez.readthedocs.io/en/latest/device-api/), [Agent API](https://bluez.readthedocs.io/en/latest/agent-api/)다.

### S4 재생과 출력 보호

- play_url마다 새 MPV 프로세스를 하나 실행한다. 서비스가 허용 출처에서 직접 받아 표준 입력으로 넘긴다. MPV 인자와 오류에 URL을 싣지 않는다. 리디렉션은 5회 이내에서 매번 현재 허용 출처와 대조한다. MPV는 정해진 오디오 컨테이너만 열며 재생목록과 외부 참조를 열지 않는다.
- 제어에는 상속한 소켓 쌍을 쓴다. 파일 경로가 있는 소켓을 만들지 않는다. 서비스가 강제 종료돼 연결이 닫히면 MPV도 종료한다.
- 대상은 BlueZ 어댑터 경로, 스피커 주소, a2dp-sink 프로필이 모두 일치하는 PipeWire 노드 하나다. MPV는 일시정지 상태로 시작한다. 실제 링크가 대상에만 연결된 것을 확인하고 임대를 다시 검사한 뒤에만 소리를 낸다. 재생 중에도 그래프 변경을 구독해 대상 소멸이나 다른 출력으로의 링크를 발견하면 프로세스를 즉시 종료하고 sink_missing을 보고한다.
- 핸즈프리를 함께 지원하는 스피커에는 WirePlumber가 장치별 중간 출력을 둘 수 있다. 같은 장치에 속하고 그 끝이 대상 노드에만 연결된 경우에만 허용한다.
- MPV 스트림에 node.linger=true와 볼륨·대상 복원 금지 속성을 추가한다. linger는 대상이 잠시 준비되지 않았을 때 세션 관리자가 스트림을 없애지 않게 한다. 기다리는 시간은 서비스가 제한한다.
- position과 duration은 조회할 때 MPV의 현재 값을 넣는다. 위치 변화만으로는 이벤트를 보내지 않는다. 파이프로 읽는 MP3, WAV, OGG, AAC의 duration은 그때까지 받은 분량이라 계속 바뀐다. 한 번만 정해진 값이거나 끝까지 받은 뒤의 값만 보낸다. 확정되거나 취소되면 speaker.updated를 보낸다. 빨리 확정되도록 버퍼를 32MiB로 둔다.
- 파이프는 다시 읽을 수 없으므로 재생한 부분도 32MiB까지 보관하고 그 안에서만 이동한다. MPV는 범위 밖 이동에 성공이라고 답하고 움직이지 않으므로 서비스가 범위를 먼저 확인한다. 범위 밖이면 seek_range, MPV 거절·시간 초과면 seek_failed로 요청만 failed 처리한다. 임대와 재생은 유지하고 command_seq는 갱신한다. seekable 유무가 바뀌면 speaker.updated를 발행하며 범위 확장만으로는 발행하지 않는다. 명령은 다시 재생할 준비가 된 뒤 끝난다.
- 자연 종료와 실패는 임대를 정리한다. lease.updated는 상태가 바뀔 때 한 번 보낸다. 마지막 error_code는 해제 후에도 상태에 남고 다음 재생을 시작할 때 지운다. volume과 muted를 생략하면 현재 값을 쓴다.
- 처음부터 끝까지 받아야 열 수 있는 MP4(moov가 뒤에 있는 파일)는 unsupported_media로 끝난다. 실시간 속도로만 전송되는 음원은 형식 판별 때문에 시작이 몇 초 늦을 수 있다.

### S4 서명 업데이트와 롤백

- 업데이트는 설치기로 설치한 실행 파일에서만 동작한다. 빌드할 때 넣은 trust.json의 배포 주소와 공개키만 신뢰한다. 이 파일이 없는 빌드는 self_update를 알리지 않는다. 키를 교체할 때는 새 키를 추가한 버전을 기존 키로 먼저 배포하고, 다음 버전에서 기존 키를 뺀다.
- release.json은 ECDSA P-256과 SHA-256으로 서명한다. 필드는 format(1), version, supported_api_majors, release_url, assets다. asset은 name, os, arch(arm64/x86_64), glibc(필요한 최저 버전), size, unpacked(실행 파일 크기), sha256을 담는다. 서명을 확인하기 전에는 내용을 해석하지 않고, 해시를 확인하기 전에는 압축을 풀지 않는다. 압축 파일에서는 bluadio 하나만 꺼낸다. 현재보다 높은 정식 버전만 설치한다.
- 서비스는 시작 후 5~30초 사이와 이후 6시간마다 목록을 확인한다. 아직 결과가 없는데 실패하면 10분 뒤 다시 확인한다. 확인이 끝날 때마다 update.updated를 보낸다. 설치는 사용자가 HA 또는 bluadio update로 선택할 때만 한다.
- 등록된 관리자는 별도 허용 없이 업데이트를 설치할 수 있다(0.3.1, 소유자 결정). 등록할 때 이미 지문과 일회용 코드를 확인하고, 서명된 상위 정식 버전만 설치하기 때문이다. GET /v1/state의 scopes로 알린다. 로컬 명령은 사용자 전용 제어 소켓을 쓴다.
- 미종료 임대나 진행 중인 제거가 있으면 busy로 거절한다. 같은 이벤트 루프 단계에서 잠그고, 다운로드부터 결과 확정까지 새 임대·검색·제거를 거절한다. 다운로드 실패는 현재 버전에 영향을 주지 않는다.
- 전환은 별도 사용자 유닛 bluadio-update.service가 맡는다. 이 유닛은 전환 전 버전의 사본으로 실행하므로 새 버전이 시작되지 않아도 복구할 수 있다. 진행 기록은 update.json에 단계마다 저장한다. 부팅 링크는 결과가 확정될 때까지 남는다. 전환 중 전원이 끊기면 다음 시작에서 이전 버전으로 되돌린다. 상태 검사까지 통과한 뒤 끊겼다면 새 버전을 확정한다.
- 상태 검사는 버전, HTTPS 응답, DB 무결성, 브리지 ID, 인증서, 관리자, 등록 여부를 본다. 전환 전에 어댑터를 조회할 수 있었다면 전환 후에도 가능해야 한다. 90초 안에 연속 두 번 통과하지 못하면 되돌린다.
- 되돌릴 때 이전 DB 파일로 교체하지 않는다. 스키마가 새 버전이면 이전 스키마에 현재 행을 옮겨 세대 상한, 종료 기록, 요청 결과, 제거와 권한 폐기를 유지한다. 이를 위해 열과 테이블은 추가만 한다. 이전 버전이 쓰는 열을 없애면 data_incompatible로 멈춘다. 브리지 ID, 인증서 지문, 관리자 검증값은 전환 전에 기록한 값으로 맞춘다.
- 복구가 세 번 실패하면 restore_failed로 끝내고 두 실행 파일과 백업 DB를 남긴다. 업데이트에 성공하면 백업 DB의 행을 지우고 스키마만 남긴다.
- rollback은 직전에 정상 동작한 버전 하나로만 돌아간다. 서비스가 멈춰 있어도 실행할 수 있다.
- GET /v1/update의 status는 결과를 10분간 보여준 뒤 idle로 돌아간다. request_id와 error_code는 다음 작업까지 남는다. 작업 결과는 GET /v1/requests/{request_id}에서 계속 조회한다. 되돌린 업데이트는 failed로 기록한다. 상태가 바뀌면 update.updated 이벤트로 같은 내용을 보낸다.

## 미디어 플레이어 확장 (M1–M5)

목표는 기존 PLAY_MEDIA, BROWSE_MEDIA, PLAY, PAUSE, STOP, VOLUME_SET, VOLUME_MUTE, 조건부 SEEK에 다음 10개 기능을 더하는 것이다. 전원, 입력 선택, 그룹은 제외한다.

1. HA는 VOLUME_STEP과 요청자가 제공한 표시 정보를 처리한다. URL과 재생 목록은 저장하지 않는다.
2. HA가 스피커별 메모리 대기열과 PREVIOUS_TRACK, NEXT_TRACK, CLEAR_PLAYLIST, MEDIA_ENQUEUE, REPEAT_SET, SHUFFLE_SET을 관리한다. 수동 전환은 기존 play_url을 사용한다. 확장 프록시만 play_url의 선택 인자 hold_at_end를 받아 정상 종료 후 최대 15초간 같은 임대를 유지하고 completed_request_id를 보고한다. HA는 현재 재생 요청과 임대·세대가 일치할 때 한 번만 이어 재생한다. 오류·중지·재시작·소유권 변경은 자동 재생의 근거가 될 수 없다.
3. MEDIA_ANNOUNCE는 활성 트랙을 프록시에서 잠시 멈추고 동일 출력에서 안내 후 원래 상태를 복구한다. 정지·교체·임대 만료가 우선한다.
4. SEARCH_MEDIA는 HA 미디어 소스의 오디오 검색을 사용한다.
5. SELECT_SOUND_MODE는 프록시가 허용한 고정 필터만 적용한다. 기본은 필터 없음이다. 확장 지원은 스피커 상태의 player_extensions로 판별한다. 미지원 프록시에 새 명령을 보내지 않는다.

### 확장 계약과 호환성

- 스피커 상태에 `player_extensions: 1`이 없으면 기존 명령만 전송한다. HA는 `enqueue: play`로 쌓은 목록에서 수동 이전·다음 곡을 제공한다. 자동 전환이 필요한 add와 next는 거절한다.
- 확장 경로에서 `play_url`은 선택 인자 `hold_at_end`(기본 false)와 `sound_mode`(기본 Flat)를 받는다. `completed_request_id`는 볼륨 등 후속 명령과 무관하게 정상 종료한 play_url의 request_id다. 안내 단독 재생은 종료 대기를 요청하지 않는다.
- M3의 `announce(url)`은 원곡의 일시정지 여부를 보존하고 기존 주소 정책과 출력 검사를 적용한다. 안내 제한은 120초다. 볼륨·음소거·일시정지·재개는 대기 중인 안내도 중단한다. 정지나 교체로 취소된 안내는 원곡을 재개하지 않는다.
- M5의 `sound_mode(sound_mode)`는 Flat, Voice, Bass만 받는다. 각각 필터 해제, 음성 대역 제한, 고음 감쇠다. 임의 필터 문자열은 허용하지 않는다.

## USB DAC, AUX, HDMI 출력

API v1의 스캔과 명시적 등록 절차를 공유한다. PipeWire의 ALSA 하드웨어 출력 하나를 capacity 1인 transport=local 경로로 표시한다. 후보는 capability=local_output, 등록 후 bond_state=local이며 output_type은 USB DAC, AUX, HDMI 중 하나다. 프록시 ID와 출력 식별자를 함께 사용해 다른 방의 동일 모델을 분리한다. Bluetooth 페어링, 연결 유지와 OS 기본 출력 변경은 수행하지 않는다.
장치 이름·일련번호·버스 경로와 노드 이름을 해시한다. 재생 중에는 실제 링크와 노드 세대를 감시한다. 성공한 빈 조회는 즉시 반영하며 일시적인 목록 조회 오류는 두 번까지 이전 목록을 유지한다.

## 출력별 음질 설정과 진단

HA가 스피커별 선호값을 보관한다. hass-bluadio 0.8.0부터 스피커 기기의 선택 엔티티로 고른다. 기본값은 자동이다. 선택한 경로의 스피커 상태에 `output_preferences: 1`이 있고 자동이 아닐 때만 다음 `play_url`의 `args.output_preference` 문자열로 전달한다. 기존 프록시와 컨트롤러는 추가 필드 없이 동작한다.

- Bluetooth는 `quality`, `ldac`, `aptx_hd`, `aptx`, `aac`, `sbc_xq`, `sbc`를 허용한다. 승인한 어댑터와 주소로 확인한 장치에서 제공하는 A2DP 프로필만 MPV 실행 전에 요청한다. 프로필 저장을 요청하지 않는다. 전환 중에는 출력 노드가 교체될 수 있어 같은 장치의 프로필과 승인된 출력을 재확인한다. 전환 확인 시간이 초과되면 재시도하지 않는다.
- USB DAC, AUX, HDMI는 `44100`, `48000`, `88200`, `96000`, `192000` 중 하나를 MPV 출력에 요청한다. 시스템 전체 클록은 변경하지 않는다.
- 선택값과 별도로 `output_audio`는 PipeWire 출력 노드의 `codec`, 현재 Format의 `rate`(Hz), `channels`, `format` 중 확인된 필드만 포함한다. HA는 재생 또는 일시정지 상태인 단일 경로에서만 센서 값을 읽는다. 비트레이트와 DAC 내부 변환은 추정하지 않는다.

### 지원 목록과 일치 여부

프록시는 기존 PipeWire 조회에서 승인된 경로의 A2DP EnumProfile 또는 유선 raw audio EnumFormat을 읽어 스피커별 `output_options`를 제공한다. 유선은 샘플레이트 단독 또는 같은 형식에서 확인한 `48000/S16LE` 형태의 조합을 사용한다. 형식은 S16LE, S24LE, S24_32LE, S32LE, F32LE를 지원한다. 자동 경로는 온라인 경로들이 보고한 선택지를 모으고 고정 경로는 해당 프록시만 사용한다. 실제 재생 직전에 대상에서 지원 여부를 다시 확인한다. 확인되지 않으면 같은 출력에서 기존 설정을 유지한다.

`output_audio.requested`는 곡 시작 시 요청이며 `fallback`은 지원 정보 없음 또는 변경 실패 사유다. HA는 요청값과 저장값을 각각 현재 Format 및 코덱과 비교한다. 하나라도 확인된 불일치가 있으면 mismatch, 모두 확인되면 match, 정보가 부족하면 unknown이다. 자동과 음질 우선은 구체적인 형식이 아니므로 구분한다.

### 유선 24비트

MPV의 S32는 전달 형식이다. 실제 출력은 PipeWire ALSA 노드가 해당 레이트와 함께 제공한 S24LE 또는 S24_32LE로 요청한다. S32LE를 24비트로 추정하지 않는다. 기존 audio.format이 UNKNOWN이고 승인된 출력이 suspended 상태이며 입력 링크가 없을 때만 노드 설정을 임시 변경한다. 재생이 시작되면 같은 장치와 노드 일련번호 및 임시 설정값을 확인하고 UNKNOWN으로 복원한 뒤 다시 읽는다. 시작 전 중단 시에는 재생 작업과 MPV를 먼저 종료한다. 다른 노드나 외부 변경을 덮어쓰지 않는다.

## 동일 어댑터의 A2DP와 Home Assistant BLE 프록시 병행 (선택 기능)

HA의 프록시 설정에 ‘Bluetooth 프록시 사용’ 옵션을 둔다. 같은 컨트롤러에서 A2DP 재생 중에도 다른 기기의 BLE 광고 수신과 승인한 GATT 연결·통신을 동시에 유지해야 한다. 장시간 시험은 조합별 안정성을 판단하는 데 사용한다. 지원 단위는 보드·컨트롤러·펌웨어·커널·BlueZ 조합이다. 기능 비트만으로 지원을 선언하지 않는다.

- 기존 설치와 신규 설치 모두 BLE 기본 꺼짐. 장시간 시험 전에도 사용자가 겸용을 선택할 수 있다. 미검증 조합은 실험적 기능으로 표시하고 오디오 끊김 가능성과 해제 경로를 안내한다. 오디오 전용·BLE 전용·사용 안 함도 어댑터별로 선택할 수 있다. 연결 허용은 별도 선택이며 초기 슬롯은 1개다. 어댑터당 1~8개를 지정하며 복수 슬롯은 실험적이다.
- 기존 인증과 관리자 소유권을 유지한다. API v1에 선택 기능 `ble_proxy`를 협상하고 양쪽 지원과 보호된 전송이 확인되어야 시작한다. 어댑터별 버전, 스캔 모드, 연결 가능 여부, 전체·잔여 슬롯, 지원 GATT 동작을 구분한다. 구버전, 미지원 환경, 협상 실패 시 오디오만 유지한다.
- 광고·GATT는 오디오 이벤트와 분리한 인증 채널을 쓴다. 출처, 세션 세대, 순번, 관측 경과 시간, 주소와 유형, RSSI, 이름, 송신 전력, 서비스 UUID·데이터, 제조사 데이터를 보존한다. 원시 광고는 실제 수집 가능한 경우에만 제공한다. 제한된 큐에서 광고 유실을 계수하고 연결 이벤트 누락 시 상태를 재동기화한다. 주소·광고·인증 정보는 로그와 진단에서 제외한다.
- 자동 스캔은 BlueZ 광고 모니터를 이용하다 HA 요청(`POST ble/active-window`) 동안만 활성으로 전환하며 서비스 타이머로 복귀한다. 모니터 미지원 시 자동은 활성으로 동작한다. HA의 짧은 어댑터 식별자는 브리지와 어댑터 ID 조합에서 파생한다.
- 새 설정은 `connect_enabled`와 `allow_all`을 함께 켜면 주소 등록 없이 연결한다. 기존 설정에서 `allow_all`이 없으면 이전 주소 제한을 유지한다. 동일 어댑터에서 같은 주소에는 동시에 한 슬롯만 배정한다.
- 능동/수동 스캔과 능동 연결은 독립 기능이다. 서비스가 어댑터별 연결 정책을 검사하고 슬롯을 원자적으로 배정한다. 승인된 대상만 연결하고 서비스·특성·디스크립터 탐색, MTU와 쓰기 크기, 읽기, 응답 유무별 쓰기, Notify/Indicate 구독·해제, 인증·페어링, 명시적 페어링 해제, 서비스 변경 시 캐시 무효화를 다룬다. 연결별 핸들과 요청 ID를 검증한다. 결과 불명인 쓰기·페어링은 반복하지 않는다.
- 옵션을 끄면 선택을 저장하고 신규 BLE 요청을 차단한다. HA는 원격 스캐너를 해제하고 서비스는 자신이 시작한 BLE 검색·구독·연결만 정리한다. 어댑터 전원, 스피커 등록, 재생과 오디오 임대를 유지한다. 프록시가 오프라인이면 정리 대기로 표시하고 재접속 시 꺼짐을 먼저 적용한다. 다시 켜기 전까지 BLE 작업을 시작하지 않는다.
- 연결 단절, 재시작, 업데이트, 비활성화 및 제거 시 자체 구독과 슬롯을 회수한다. 다른 앱의 연결과 기존 bond를 보존한다. 장애 시 오디오를 보호하고 BLE 중단과 복구 방법을 알린다. 이 경우 동시 사용 시험은 실패다.

### BlueZ와 오디오 자원 공유

기존 `BlueZ.scan`은 한 어댑터에 관찰자 하나와 `bredr` 필터를 쓴다. BLE는 별도 D-Bus 클라이언트의 검색 세션으로 소유권을 분리한다. [BlueZ의 필터 병합](https://bluez.readthedocs.io/en/latest/adapter-api/)을 고려해 각 수신자가 결과를 다시 판별하고 자신이 시작한 세션만 정지한다. `Transport=le`만으로 수동 스캔을 보장하지 않는다. 실제 모드 및 중복 광고·스캔 응답·변경 없는 데이터 전달을 대조한다. RSSI 변경 횟수를 패킷 수로 취급하지 않는다.

[Device1 연결 범위](https://bluez.readthedocs.io/en/latest/device-api/)를 고려해 BLE 전용 연결을 확인할 수 없는 이중 모드 장치는 일반 Connect로 열지 않는다. 동일 장치의 공유 상태에서는 전체 Disconnect·RemoveDevice와 유휴 정리를 차단한다. 이름 변경으로 스피커 경로를 바꾸지 않는다. BLE 슬롯은 오디오 임대와 분리하고 페어링 Agent는 승인한 작업에만 응답한다. 대량 광고 처리로 MPV 감시와 임대 갱신을 지연시키지 않는다.

## Bluetooth 장치 확장 (계획 D1–D9)

기존 오디오 출력과 BLE 프록시를 유지하면서 승인한 장치의 배터리, AVRCP, HID 입력과 Bluetooth 마이크를 추가한다. 스마트폰 연동과 트래커는 제외한다. 아래 계약은 구현 전 제안이며 지원 여부는 양쪽 버전과 실기기 검증 결과에 따른다.

### D1 공통 등록과 API v1 계약

- 서비스가 기존 `capabilities`에 가용한 `bluetooth_devices`, `battery`, `avrcp`, `hid_input`, `audio_input`만 광고한다. HA는 지원하는 교집합만 사용한다. 구버전은 새 경로를 호출하지 않아도 기존 검색·등록·재생·BLE를 계속 이용할 수 있다.
- 등록은 프록시의 안정적인 `device_id`로 참조하고 기존 `device_key`, `adapter_id`, 해당하는 경우 `speaker_id`와 연결한다. 같은 헤드셋의 출력·입력·버튼·배터리는 한 장치에 속한다. 기존 스피커 ID와 bond를 유지하며 이름이나 임시 주소로 병합하지 않는다.
- 장치 상태는 `paired`, `connected`, 프로필별 상태, 확인된 `capabilities`와 승인한 `enabled_features`를 구분한다. 장치 기능은 `audio_output`, `battery`, `avrcp`, `hid_input`(하위 유형 포함), `audio_input`이다. 어댑터별 허용 역할과 장치별 승인을 모두 확인한다. 기존 설정은 유지하며 배터리 관측만 기본 활성화한다. 새 자동 연결, 버튼 전달, 볼륨 동기화와 캡처는 기본 꺼짐이다.

| 계획 경로 (공통 접두어 `/v1` 생략) | 계약 |
|---|---|
| GET /devices, GET /devices/{id} | 승인된 목록과 장치별 최신 상태, 기능 및 설정 |
| POST /devices | 기존 스캔의 유효 후보와 승인 기능으로 등록 작업 시작. 202와 job_id를 반환하고 기존 작업 조회 방식을 공유 |
| DELETE /devices/{id} | 등록 제거. 공유 기능과 기존 스피커에 영향이 있으면 범위 확인 전 거절. OS 페어링 해제는 별도 승인 |
| POST /devices/{id}/connect, POST /devices/{id}/disconnect | 명시한 기능의 연결과 해제. 기존 출력은 스피커 임대 계약 유지 |
| PUT /devices/{id}/config | 설정 버전과 승인 기능, 재연결 정책, 입력 허용 목록 갱신 |
| POST /devices/{id}/learn | 선택 장치에서 다음 입력 하나만 학습. 취소 또는 제한 시간 만료 시 폐기 |
| GET /devices/events | 인증된 WSS로 초기 상태와 장치 변경 및 실시간 입력 전송 |
| POST /audio-input/sessions | 장치와 캡처 소유권 확인 후 한시적 session_id 발급 |
| GET /audio-input/sessions/{id}/stream | 세션 소유자 한 명에게만 WSS 음성 전송 |
| DELETE /audio-input/sessions/{id} | 캡처 종료와 자원 회수. 이미 종료된 세션도 안전하게 처리 |

기존 HTTPS 인증·인증서 고정·관리자 권한을 적용한다. 변경 요청은 `request_id`와 소유자, 대상, 인자를 대조한다. 같은 요청의 결과를 재사용하고 결과 미확인 시 상태부터 조회한다. 페어링·재생은 기존 임대와 세대를 유지한다. 입력과 캡처는 승인된 프록시·어댑터에 고정하고 자동 장애 전환하지 않는다.

이벤트는 `stream_id`, `sequence`, `device_id`, `type`과 유형별 데이터를 담는다. 연결마다 새 스트림을 열고 이전 스트림과 중복 순번을 버린다. 누락 시 상태를 다시 읽고 눌림 상태를 초기화한다. 과거 입력·명령·음성은 재전송하지 않는다. 상태 이벤트는 `device.connected`, `device.disconnected`, `device.capabilities_changed`, `battery.changed`, 입력은 `avrcp.command`, `avrcp.volume_changed`, `hid.input`, `hid.learned`, 캡처는 `audio_input.started`, `audio_input.stopped`, `audio_input.error`를 사용한다. 학습 결과는 요청자에게만 전달한다.

### D1 장치와 연결 소유권

`devices.py`가 기존 BlueZ 등록과 스피커 경로를 참조하고 `api.py`와 `proxy.py`가 같은 상태를 사용한다. 스피커 등록의 A2DP Sink 검증을 유지한다. 일반 장치는 별도 검색 필터로 찾고 선택한 프로필을 검증한다. 키보드 인증은 해당 후보와 작업에 한정한 BlueZ Agent로 처리한다. PIN은 일시 표시만 하고 시간 초과·취소 시 이번 작업의 자원만 정리한다.

장치별로 출력·HID·캡처·BLE 사용자를 추적한다. 공유 중이거나 소유권을 확정할 수 없으면 전체 Disconnect, RemoveDevice, 유휴 정리를 차단한다. 개별 해제가 불가능하면 사용 중인 기능과 종료 후 재시도 방법을 반환한다. HID 전용 장치가 재생 슬롯을 영구 점유하지 않게 한다.

### D2 배터리

`battery.py`는 BlueZ Battery1.Percentage의 초기값과 PropertiesChanged, 인터페이스 소멸을 관찰한다. 0부터 100까지의 유효값과 출처, 가용성을 제공한다. 연결 해제·BlueZ 재시작 후 재확인 전까지 값을 무효화한다. 별도 연결이나 GATT 폴링을 하지 않는다. 좌우·케이스·충전 여부는 명시적인 자료가 있을 때만 구분한다.

### D3–D4 AVRCP

`avrcp.py`에서 Media1.RegisterPlayer로 MPRIS 플레이어를 등록하고 기존 세션 플레이어와의 경합 및 발신 경로 식별 가능성을 먼저 검증한다. play, pause, play_pause, stop, next, previous 중 수신한 명령만 전달한다. 발신이 불분명하면 장치 이벤트와 제어를 모두 억제한다. HA 제어 모드에서도 서비스가 MPV 명령을 중복 실행하지 않는다. HID와 겹치는 미디어 키는 장치별로 한 입력원만 선택한다.

`device_volume`을 제공하는 서비스에서만 `volume_set`의 `args.volume_axis`에 `device`와 현재 `args.connection_epoch`를 지정해 장치 음량을 조절할 수 있다. 생략하거나 `mpv`를 지정하면 기존 소프트웨어 음량을 조절한다. 제어 대상을 변경할 때는 새 대상의 현재 값을 보내야 하며 선택 요청 자체는 쓰기를 수행하지 않는다. 다른 값은 `volume_axis_locked`로 거절한다. 이후 각 명령은 한쪽 이득만 변경한다. `speaker.volume`은 MPV 이득, `avrcp_volume.volume`은 장치 보고값이며 축을 바꿀 때 한쪽 값을 다른 쪽으로 복사하지 않는다. 활성 재생 임대와 단일 A2DP 전송을 확인한 뒤 MediaTransport1.Volume을 한 번만 쓴다. 기존 MPV 이득과 장치 이득 중 사용자 조절 축을 하나로 고정한다. 실효 음량을 보존할 수 없으면 전환을 거절한다. 반올림 오차와 자체 쓰기 반향을 걸러내고 시스템 기본 볼륨은 변경하지 않는다.

### D5–D6 HID

장치 응답의 `standard_hid_keys: true`는 양쪽 `hid_keys.py`에 정의한 Linux EV_KEY 이름을 지원하며 승인 개수 한도는 전체 입력 종류 수임을 나타낸다. 기존 승인 목록을 자동 확장하지 않는다. 키 이름과 번호는 두 저장소에서 함께 관리한다.

`hid_evdev.py`는 Classic HID와 BLE HOGP의 Linux 입력 노드를 sysfs와 BlueZ 장치에 대조한다. 재연결과 노드 번호 재사용 시 다시 검증한다. USB·내장 입력과 출처 불명 노드는 제외한다. 사용자 서비스에 필요한 노드만 허용하고 권한 부족 시 해당 기능만 중지해 설정과 회수 방법을 안내한다. 전체 input 그룹 권한이나 독점 grab을 기본 적용하지 않는다.

`hid.py`는 허용한 control과 action만 전송한다. press/release, repeat, scroll_up/down을 지원하고 선택한 키에 한해 단조 시계로 short_press, long_press, double_press를 구분한다. 이중 입력 판정 중 단일 동작을 중복 확정하지 않는다. 절대 포인터 좌표는 버린다. 마우스·트랙볼 상대 이동량은 기본 차단하며 `rel_motion`을 명시적으로 추가한 경우에만 장치별 `pointer_interval_ms`(기본 250ms, 정수 100~5000ms) 동안 REL_X/Y를 합산해 `hid.input`의 `action=move`, `value={dx,dy}`로 보낸다. 합이 두 축 모두 0이면 발행하지 않는다. 구독 시작, 스트림 손실, 설정 변경, 학습, 연결 종료 시 미발행 이동량은 폐기한다. 게임패드 축은 임계값과 빈도 제한을 적용한다. 문자열 조합·입력 이력 저장을 금지한다. 학습 중에는 자동화 전송을 멈추고 연결 종료 시 타이머와 눌림을 초기화한다.

### D7–D9 마이크와 복구

`audio_input.py`가 세션을 관리하고 `audio_capture.py`와 `graph.py`가 HFP/HSP 입력을 검증한다. 헤드셋에 대응하는 게이트웨이 역할과 PipeWire 소스가 실제로 제공되어야 한다. 어댑터·장치·프로필·링크를 확인한 뒤 캡처하고 기본 마이크나 모니터로 이동하지 않는다. 별도 출력부터 지원한다.

소유자 스트림이 준비된 동안만 PCM S16LE 단일 채널 16 kHz, 20 ms(640바이트) 프레임으로 변환해 전송한다. 기본 상한 30초, 짧은 유한 큐를 사용한다. 미접속 만료, 지연 초과, 음소거, 종료, 경로 변경, 인증 철회, 통신 단절 시 즉시 캡처와 버퍼를 폐기한다. 음성과 인증값을 파일·로그·진단에 남기지 않는다.

동일 헤드셋은 별도 승인과 복구 검증 후 허용한다. HA의 일시정지 확인 → HFP 전환 → 캡처 종료 → 원래 A2DP 링크 검증 → HA에 복구 결과 전달 순이다. 복구 실패 시 다른 출력으로 보내지 않고 원래 장치 재연결을 안내한다. 서비스 재시작 시 녹음과 재생을 자동 재개하지 않는다.

### D1–D9 보완 계약과 장애 처리

장치 상태 조회와 이벤트 복구에 같은 기준을 적용한다. 다음 필드는 해당 기능을 협상한 장치에만 추가한다. 누락된 값은 미확인으로 처리한다.

| 상태 | 양쪽의 판단 기준 |
|---|---|
| `connection_epoch` | 서비스가 연결마다 새로 부여하는 식별자. 재시작 후 재사용하지 않는다. 이전 연결의 버튼·볼륨·배터리 보고는 폐기한다. |
| `input_attribution` | `verified`일 때만 해당 장치의 미디어 명령을 전달한다. `ambiguous` 또는 `unknown`이면 진단 사유만 제공한다. |
| `profile_transition` | 평상시 `idle`, 전환 준비 `preparing`, 입력 사용 `capturing`, 출력 복구 `restoring`, 복구 실패 `restore_failed`를 구분한다. 전환 상태만으로 실제 수음을 표시하지 않는다. |
| `output_ready` | 선택한 출력 프로필과 대상 노드가 일치해야 참이다. 재생 직전 실제 스트림 링크 검증은 별도로 유지한다. |

D9를 지원하는 양쪽에서만 `/v1/devices/{id}/restore-output` 경로에 POST 요청을 제공한다. 가용성은 `capabilities`의 `output_recovery`로 알린다. 소유자와 현재 연결을 확인하고 `restore_failed`에서 캡처가 끝난 경우에만 명시적 복구 요청을 받는다. `request_id`별 한 번만 처리하며 응답이 불명확하면 장치 상태를 재조회한다. 이 작업은 원래 출력 경로만 복구하고 음악·음성 명령을 다시 실행하지 않는다.

#### 서비스의 경합 방지와 판정 순서

- **D1 연결 관리** — 현재 BLE 공유 여부를 확인하는 유휴 정리, 프로필 해제, 전체 연결 해제, 등록 삭제와 bond 제거 경로가 같은 장치별 사용 목록을 확인하게 한다. 비동기 대기 뒤 실제 변경 직전에 다시 검사한다. 명시적 연결 해제는 예약된 재연결도 취소한다. 재연결이 승인된 장치라도 같은 어댑터가 재생·캡처 중이면 백그라운드 시도를 미룬다. 실패가 확정된 경우에만 간격을 늘리고 단시간 반복 단절 시 자동 시도를 중지한다. 조회 실패를 미페어링으로 해석하거나 어댑터를 자동 초기화하지 않는다.
- **D2 상태 복원** — 구독을 먼저 설정하고 초기 상태를 읽는다. 조회 중 수신한 새 변경을 오래된 조회 결과로 덮지 않는다. 재구독 시 현재 연결에서 다시 확인하며 배터리 값의 부재와 0%를 구분한다.
- **D3 발신 판정** — 직전 상태가 바뀐 장치, 마지막 재생 대상, 실행 중인 플레이어 수만으로 발신자를 결정하지 않는다. 장치 귀속 근거가 없는 명령은 전달하지 않는다. 기본 설치에 원시 Bluetooth 패킷 접근 권한을 추가하지 않는다. 마지막 사용자가 기능을 끄면 Bluadio가 등록한 플레이어와 구독을 해제한다. 등록을 공유하면 다른 장치의 사용 여부부터 확인한다.
- **D4 음량** — 경로와 연결별로 보낸 목표값과 실제 보고값을 분리한다. 장치의 표현 단위로 환산한 볼륨과 음소거가 일치할 때만 해당 쓰기의 반향으로 처리한다. 직후에 들어온 다른 값까지 시간 기준으로 버리지 않는다. 동시 변경 순서가 불명확하면 장치 상태를 재조회하고 재쓰기하지 않는다.
- **D7–D9 전환** — 준비 상태를 먼저 확보해 새 재생과 자동 출력 복구를 막고, 이미 시작한 설정 작업이 끝난 뒤 소유권을 다시 확인한다. HFP 전환 중 예상된 A2DP 소멸은 유휴 해제나 장애 전환의 근거에서 제외한다. 캡처가 열리기 전 취소되거나 연결이 끊겨도 서비스가 정리를 끝낸다. 프로필을 바꾼 경우에만 기존 출력을 복구한다. 실패하면 수음은 중단하고 복구 실패 상태를 유지한다. 재시작 후 전환 기록은 실제 프로필과 대조하며 세션을 되살리지 않는다.

### D9 유한 원본 복원 실험 경계

프로필 전환에서 기존 디코더의 PipeWire 링크가 사라지면 현재 재생 보호가 종료한다. 디코더를 닫은 뒤 원본 URL을 다시 요청하면 내용이 바뀌거나 서명이 만료될 수 있어 같은 곡과 위치를 보장할 수 없다. 플레이어의 내부 실험 경로는 명시적으로 보존한 원본이 완전히 도착했고 8 MiB 이하인 경우에만 메모리 사본을 사용한다. MPV에서 일시정지와 탐색 가능한 위치를 직접 확인하고 디코더를 닫으며, 새 디코더는 지정 출력 링크와 탐색 결과를 확인한 일시정지 상태로 준비한다. 사본은 중지 또는 복원 시 폐기하며 실패 시 자동 재시도하지 않는다. 기본 재생은 이 기능을 켜지 않는다.

이 내부 함수만으로 사용자 전환을 지원하지 않는다. API에서 소유자·임대 ID·세대·명령 순번과 장치 연결 세대를 검증하고 캡처 중 사용자 제어가 발생하면 즉시 전환 권한을 철회해야 한다. 캡처 종료와 원래 출력 복구, 지정된 응답 재생 완료 및 최신 의도를 모두 확인한 경우에만 원곡을 재개할 수 있다. capability 협상과 HA 연동, 실패·재시작·경합 시험 전까지 내부 인자를 API에서 거절한다.

`finite_headset_resume`을 광고하는 서비스에서는 승인된 장치와 준비된 원래 출력에 대해서만 `play_url`의 `finite_headset: true`가 유한 원본 보존을 요청한다. 이 인자는 기존 재생의 기본값이 아니며 구서비스에는 보내지 않는다. 완전히 수신하지 못하거나 상한을 넘으면 일반 재생은 계속되고 전환 요청만 거절한다.

같은 활성 임대의 `finite_suspend`는 `device_id`, `connection_epoch`, `expected_command_seq`, `play_request_id`, `resume_after`를 받는다. 같은 곡과 최신 명령을 확인하고 MPV의 pause·위치·사본을 확인해 디코더를 닫은 뒤에만 성공한다. 캡처 요청은 이 명령의 임대 ID·세대·순번을 `playback_lease`로 전달하며, 서비스는 연결 세대와 유일한 점유 임대를 함께 검증한다. 새 제어·임대 종료가 들어오면 증명을 철회하고 캡처를 즉시 중단한다. 증명당 캡처는 한 번만 허용한다.

캡처가 실제 종료되고 원래 출력이 복구된 뒤 `finite_finish`는 `suspend_seq`, 응답 `url`, 기존 `resume_after`와 같은 `resume` 값을 받는다. 동일 소유권과 명령 순번 아래 사본을 일시정지 복원하고 응답을 끝까지 재생한 다음에만 지정된 경우 원곡을 재개한다. 응답·복원 실패나 중간 사용자 제어 시 재개하지 않는다. 명령 접수는 완료가 아니므로 기존 요청 조회에서 성공을 확인하고, 불명확한 요청은 다시 보내지 않는다.

보존 요청 이후 장치가 아직 준비되지 않았으면 일반 재생을 계속하고 사본만 만들지 않는다. 이 경우 후속 `finite_suspend`는 디코더를 닫기 전에 실패한다. 캡처 증명에는 `playback_lease`의 `lease_id`, `generation`, `command_seq`만 넣고 `finite_suspend`의 `resume_after`와 `finite_finish`의 `resume`은 일치해야 한다.

`finite_headset_resume` 지원 서비스는 활성 플레이어 상태에 `finite_headset_ready`를 제공한다. 완전 수신된 사본과 현재 위치의 탐색 범위가 확인된 경우에만 true다. 이는 전환 전 예비 확인이며, 상태 조회와 실제 일시정지 사이에 조건이 바뀔 수 있으므로 `finite_suspend`에서 MPV와 소유권을 다시 확인한다. 사본으로 복원한 곡도 같은 원본을 제한 안에서 다시 보존해 후속 전환에 사용할 수 있다.

## 복구 안정화와 확장 방향

다음은 구현 전 제안이다. HID는 자동화 트리거로 사용하므로 기본 승인 범위와 기존 설정을 유지한다.

### 마이크 요청 복구 계약

HA가 요청을 저장한 직후 종료되면 서비스에 기록이 없을 수 있다. 프로필 전환 중에도 생성 결과가 아직 조회되지 않을 수 있다. 조회 404나 경과 시간만으로 미실행을 단정하거나 생성을 재전송하지 않는다.

서비스는 부작용 전에 요청 ID와 대상 장치를 영속적으로 기록하고 진행 중, 성공, 확정 실패·취소, 결과 불명을 구분한다. 미수신 요청은 같은 ID의 지연 도착을 차단하는 취소 기록을 원자적으로 남긴 뒤에만 취소를 확정한다. 진행 중인 요청은 취소로 덮어쓰지 않는다. 토큰과 음성은 저장하지 않는다.

HA는 요청과 대상이 일치하고 미실행 또는 수음 종료가 확인돼야 대기 기록을 해제한다. 생성 성공 시 세션 ID로 종료하고 출력 복구 상태도 별도로 확인한다. 새 계약은 capability로 구분한다. 구형 서비스에서는 기존 조회를 유지하고 미확정 사유와 복구 절차를 안내한다.

### 프록시 식별과 진단

서비스는 고정 ID와 표시 이름을 분리하고 전체 어댑터명을 보존한다. HA는 기존 자동화의 기본 이름과 다른 프록시의 사용자 지정 이름이 충돌하면 변경을 거부하고 다시 선택하도록 안내한다. 선택 상태는 식별 접미사를 포함해 255자 이내로 유지한다. 잘린 이름이나 ID 앞부분이 같아도 구분한다. ID 기반 액션도 등록 경로와 사용 중 잠금을 검증한다.

### 확장 순서와 책임

1. 실제 출력, 프로필, 연결 및 복구 실패 원인을 제공한다. 진단에서 인증 정보와 개인 식별 정보, 입력 내용을 제외한다. HID 트리거 조합은 HA가 처리한다.
2. HA가 시간대·재실 조건을 판단하고 서비스는 승인된 장치만 연결한다. 알림 방송은 소유권과 명령 순번을 확인하고 복구 가능한 음원만 재개한다. 라이브 스트림과 탐색 가능한 파일을 구분한다.
3. EQ·밸런스·음량 상한·지연은 Bluadio 출력에 한정한다. Music Assistant와 그룹 제어는 출력별 성공·실패를 구분한다. 정밀 동기화는 시계 편차, 버퍼와 Bluetooth 지연을 측정한 뒤 판단한다.
4. Bluetooth 수신기와 독립 음성 위성은 별도 승인 아래 A2DP·HFP·BLE 공존과 수음 중단을 먼저 검증한다.
