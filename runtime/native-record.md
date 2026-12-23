# Orca·Codex 실행 메타데이터 확인

## 명시한 종료 worker의 source 조회와 캡처

`capture_native_usage.py`는 이미 완료된 **로컬 Orca 구조화 Codex worker 한 개**에만 사용한다. Python API는 `capture(*, project, request_id, role, task_id, dispatch_id, provider_session, codex_binary, codex_home, orca_cli, output, timeout=60, sessions_root=None)`이며 stdlib만 사용한다. 다음은 가상 경로·ID다.

```sh
python3 scripts/capture_native_usage.py \
  --project /example/project --request-id request_example --role backend \
  --task-id task_example --dispatch-id ctx_example --provider-session session_example \
  --codex-binary /example/bin/codex --codex-home /example/private/codex-home \
  --orca-cli /example/bin/orca --output /example/private/records/worker.json --timeout 60
```

실제 절대 경로와 정확한 식별자를 호출자가 선택한다. 기본 호출에서 실행 파일·home·project·source의 symlink는 미지원이며 home은 현재 소유자 전용 디렉터리여야 한다. source는 선택 home 아래여야 한다. 출력은 기존 비공개 경로 검사와 exclusive 0600 생성을 사용한다. 기존 출력·원본·DB·ledger·hook·정책을 수정하지 않는다. 실패 stdout/stderr에는 경로·예외 원문을 내보내지 않는다. 종료 0은 메타데이터 저장 성공이며 사용량 측정 성공은 별도로 `status`와 저장 파일의 `dispatch_usage`를 확인한다. 실패는 종료 2다.

공식 `orca orchestration worker-show --dispatch ID --full --environment local --json`의 정확한 task/dispatch와 `lifecycle_io.exited`로 native 종료를 확인한다. 그 다음 유한 `codex app-server --listen stdio://` 자식에 [공식 stdio 프로토콜](https://learn.chatgpt.com/docs/app-server)의 `initialize`, `initialized`, `thread/read`(`threadId` 정확히 지정, `includeTurns=false`)만 보낸다. 목록 탐색·resume/start/fork·모델 실행·socket listener는 없다. 응답의 home·thread ID/cwd/source/originator와 원본의 session_meta를 모두 검사한다. `notLoaded`만으로 종료를 인정하지 않으며 API의 model/effort는 턴 실행 telemetry가 아니다.

총 실행 제한은 기본 60초, 최대 120초이며 정리에는 소유 자식당 최대 2초가 추가될 수 있다. 각 프로세스 stdout+stderr 합계는 8 MiB, JSON 깊이는 64다. 원본은 기존 128 MiB/행 8 MiB 한도를 그대로 적용한다. 오류 시 생성한 자식만 종료·회수한다. notification payload·preview·메시지·도구·추론 원문은 결과에 저장하지 않는다. 필요한 source 해시·행 경계와 원래 worker-show 응답 해시는 provenance로 유지한다.

성공 출력은 `--output /example/private/records/worker.json`의 metadata와 `/example/private/records/worker.json.worker.json`의 최소 launch receipt 두 파일이다. API·CLI 입력은 같으며 receipt 경로는 출력 이름에 `.worker.json`을 붙여 정한다. 두 경로 모두 실행 전에 기존 비공개 경로 검사와 존재 여부를 확인하고 각각 exclusive 0600으로 생성한다. receipt에는 선택한 dispatch의 id/taskId/processIncarnation, worker dispatchId와 requested/effective의 agent/model/effort만 담는다. parser가 이 실제 receipt에서 계산한 정확한 `kind/path/sha256`를 observed stage에 보존하므로 기존 `trace_usage.import_usage`와 `trace_profiles` 검증을 변경하지 않고 수입·replay할 수 있다. 원래 전체 응답 해시와 최소 receipt 해시는 다른 자료의 해시다. requested/native-effective/실제 turn context 값을 서로 대체하지 않는다.

두 파일의 원자적 일괄 게시를 보장하지 않는다. 파싱·저장 실패 시 출력이 없고 receipt의 소유 식별값이 생성 직후와 같을 때만 이번 호출의 receipt를 제거한다. 이미 출력이 존재하거나 receipt 교체·변경이 관측되면 보존하며, 정리 실패·강제 종료는 private orphan/부분 파일을 남길 수 있다. 기존 파일은 덮어쓰거나 자동 복구하지 않는다. 출력과 receipt를 함께 보관하고, 실패 후에는 정확한 두 경로와 상태를 사람이 확인한 뒤 새 출력 이름으로 재실행한다. 이 합성 capture→Store/import→replay 검사는 실제 DB 수입의 완료 증거가 아니며 실제 계정 재검증은 조율자가 맡는다.

원본 읽기는 명시적 `native_record.inspect_session`의 기존 semantics다. 원본 mode 0644를 자동 chmod하거나 복사하지 않는다. 이는 `completion_sources`/`source_preflight`의 owner-only 입력 규칙을 완화하거나 우회하는 Stop 수집기가 아니다. 자동 completion collector·가짜 Stop에 연결하지 않는다. 미지원 앱/공급자·RPC·경로·불명확한 종료는 unavailable이다. 여러 턴/불완전 카운터는 기존 parser가 partial/unavailable로 보존하므로 측정 성공으로 승격하지 않는다.

현대 생성 헤더는 CLI COMMANDS 영역의 실제 `orca orchestration ask/send/task-update` 줄만 읽는다. 설명 문장에 등장하는 옵션은 바인딩하지 않는다. 기존 단순 send 헤더도 유지하며 실제 send의 task/dispatch/from 충돌·중복 선언·잘린 명령과 task 본문 위장은 거부한다.

일부 Orca 계정의 `home/sessions` 절대 symlink만 명시적으로 지원하려면 Python `capture(..., sessions_root="/example/private/sessions")` 또는 위 CLI에 `--sessions-root /example/private/sessions`를 추가한다. 기본 `None`/옵션 생략은 기존 nonsymlink·home 내부 규칙을 유지한다. 선언 루트는 절대 canonical 경로의 현재 소유자 디렉터리여야 하고 모든 조상은 nonsymlink 디렉터리여야 한다. 선택 home은 현재 소유자 전용이며, 정확한 `home/sessions`가 현재 소유자의 symlink이고 readlink 값이 선언 루트와 문자 그대로 같아야 한다. 상대 대상 alias는 미지원이다. 루트의 owner-only mode는 요구하지 않으며 원본 권한도 바꾸지 않는다.

명시적 바인딩에서 공식 thread path는 정확한 `home/sessions/...` alias 아래 또는 정확한 선언 루트 아래의 정규 절대 경로 두 형식을 지원한다. 두 이름 모두 같은 루트 아래 ordinary file로 대응하며, 루트 직접 경로도 매번 소유 alias의 절대 대상과 선언 루트의 문자 그대로 일치를 입증해야 한다. `..`·`.`·중복 구분자·상대/루트만의 경로·다른 alias/루트·접두/형제 경로·중첩/최종 symlink는 거부한다. home/root 조상과 alias의 dev/inode/uid/mode, source 경로 구성요소와 파일의 크기·mtime/ctime 식별값을 읽기 전후 및 저장 직전에 대조한다. 비공개 `capture.source_mapping`에는 explicit 바인딩 사용 여부, alias, 선언 루트와 home/root/alias 식별 근거만 추가한다. 기존 canonical source provenance와 requested/effective의 정확한 receipt kind/path/sha256, 두 exclusive 0600 산출물 및 parser 한도는 유지한다.

이 두 이름 지원은 BOUND-SOURCE-PATHS-001의 전향적 계약이다. 이전 SOURCE-ALIAS-CAPTURE-001의 고정 AC2는 루트 직접 경로를 거부했으며 기존 실패/수정 이력과 증거를 재해석하지 않는다. 옵션 생략 시 home 밖 canonical 경로와 symlink 경로는 계속 거부한다. 새 계약의 합성 CLI→등록 Store/import/replay 통과는 실제 공급자 수집·실제 DB 수입·Stop·전체 Mac 자동화·절감의 증명이 아니다.

실패는 기존 generic CLI 오류와 종료 2이며 원본과 기존 출력은 보존한다. 불일치나 관측 변경 시 자동 탐색·재시도·권한 변경 없이 호출자가 정확한 종료 worker와 alias/root를 다시 확인하고 새 출력 경로로 호출한다. 이 옵션은 호출자 선언이며 인증된 권한 부여가 아니다. 검사는 시점별 관측으로 동일 사용자의 교체 후 복구나 최종 검사 직후 경쟁을 완전히 막지 못한다. 암호학적 진위 증명이나 일반 보안 sandbox가 아니다. `completion_sources`/`source_preflight`의 개인정보 규칙을 완화하지 않는다.

이 옵션의 코드·합성/실제 CLI fixture 검사는 실제 공급자 접근 성공을 뜻하지 않는다. 정확한 실제 종료 worker의 alias 캡처·공식 카운터 대조·등록 actor의 SQLite backup/clone import·실제 import/replay와 기존 데이터 보존은 조율자가 별도로 검증한다. requested/native-effective/actual 프로필, genuine Stop의 수신 여부, whole-Mac 자동화는 각각 별도 근거가 필요하며 이 구현으로 완료를 주장하지 않는다.

두 이름 계약은 실제 계정의 canonical 경로를 반환한 종료 세션에서도 확인했다. 기존 초기·후속 배정의 새 metadata/receipt 쌍, 정확한 출처 경로·해시·0600 권한과 이전 카운터 불변을 대조하고, 원래 등록 actor로 DB 사본/실제 수입 및 중복 없는 replay를 확인했다. 이는 명시 CLI 수집 경로의 검증이며 상시 자동 수집이나 Stop 수신을 뜻하지 않는다. 기존 alias-only 계약의 실패 이력과 판정은 그대로 보존한다.

별도 복구 상태 점검에서는 해당 등록 worker의 저장 Stop 영수증과 사용량도 검증됐다. 명시 캡처가 Stop을 생성한 것은 아니며, 미귀속 영수증과 조율자·승인 검토의 수집 범위는 별도로 남는다. 정상 업무에서는 먼저 기존 영수증·측정값을 재사용하고, 누락 회수나 수집기 자체 검증에 필요한 원본만 새로 캡처한다.

실제 종료 worker에서 이 명시 경로의 토큰 측정, 비공개 DB 사본/실제 수입과 replay의 중복 방지 및 기존 기록 보존을 확인했다. 관련 최종 45개 검사와 독립 재검토 20개 방법을 통과했으며 전체 회귀의 새 통과를 주장하지 않는다. 새 자동 명령의 합성 검사, 실제 명시 수집, genuine Stop 자동 수집의 성공 여부를 구분한다. 원본 읽기·수입 성공만으로 누락된 Stop을 받은 것으로 바꾸지 않는다.

`scripts/native_record.py`는 **명시한 로컬 세션 파일 한 개**에서 작업 배정·실제 승인 모드·모델·effort·누적 사용량과 확인 가능한 배정별 사용량을 비공개 JSON으로 기록한다. 선택적으로 Orca의 `worker-show --full --json` snapshot을 대조해 원래 시작 요청값도 기록한다. 새 에이전트 실행, 권한 설정 변경, 전체 세션 폴더 탐색, 실시간 구독은 하지 않는다.

## 입력과 실행

다음 경로와 식별자는 가상 예시다. `--project`는 세션 원본 `session_meta.cwd`와 일치하는 실제 작업 디렉터리이며, 수집기를 실행하는 ai-workflow 디렉터리와 다를 수 있다. `--session-id`는 Codex 원본 세션 ID로 Orca 채팅 ID와 구분한다. 필요한 파일·ID는 해당 위임의 기존 근거와 공식 조회로 확인하고 무관한 세션을 일괄 탐색하지 않는다.

```sh
python3 scripts/native_record.py \
  --project /path/to/target-project \
  --session-file /path/to/private/session.jsonl \
  --session-id session_example \
  --task-id task_example \
  --dispatch-id ctx_example \
  --request-id request_example --role backend \
  --worker-snapshot /path/to/private/worker-show.json \
  --expect-reviewer auto_review \
  --expect-approval-policy on-request \
  --output /path/to/private/native-records/inspection.json
```

`--worker-snapshot`과 `--expect-*`는 선택 항목이다. snapshot 없이도 실제 설정·사용량을 기록하지만 시작 요청값의 출처는 `unavailable`이다. snapshot은 명시한 dispatch의 성공한 `worker-show --full --json` 응답이어야 한다. 이 CLI가 Orca를 호출하거나 snapshot을 대신 만들지는 않는다.

이미 정리된 임시 프로젝트의 보존 기록을 읽을 때만 `--archived-project`를 명시한다. 절대 경로로 전달한 과거 cwd와 원본 `session_meta.cwd`를 대조하며 폴더를 복원하지 않는다. `archived_project=true`, `live_state_verified=false`인 오프라인 메타데이터 검사다. 기본 모드와 `finish_worker.py`는 기존 프로젝트 확인을 유지하며 이 옵션을 현재 종료·정리 증거로 사용하지 않는다.

`--request-id`는 조율자가 연결한 사용자 요청 ID, `--role`은 `workflow.json`의 역할 ID이며 함께 지정한다. 요청 ID는 원본에서 발견한 값으로 위장하지 않고 `request_context.source=explicit_coordinator_input`으로 구분한다. 둘을 생략한 기존 호출도 지원하지만 요청별 합산 대상으로 표시하지 않는다.

`--expect-model`, `--expect-effort`, `--expect-sandbox-mode`도 지정할 수 있다. 기대값은 실행 설정을 바꾸지 않는다. 조직이 승인한 다른 정책을 쓰는 경우 해당 기대값만 지정한다. 명시하지 않은 기대값을 자동으로 성공 처리하지 않는다.

| 결과 항목 | 의미 |
| --- | --- |
| `binding`, `session`, `project` | 배정 머리말의 task/dispatch/Orca 채팅과 원본 Codex 세션·작업 디렉터리 대조 |
| `source` | 명시 입력 경로·SHA-256·바이트/행 수·다음 배정 경계. 실제 경로이므로 비공개 |
| `requested` | 선택한 native snapshot의 원래 모델·effort 요청. 출처가 확인된 null은 기본값 사용, 출처 없는 null은 미확인 |
| `expected` | 검사자가 CLI로 전달한 기대값. 원래 시작 요청과 별개 |
| `observed_contexts` | 배정 구간의 실제 승인 검토자·정책·모델·effort·sandbox·네트워크 설정과 원본 행·시각 |
| `verification` | 기대값 및 확인된 native 모델·effort 요청과 실제값 대조. `pass / fail / unverified / not_requested` |
| `usage` | 출처가 있는 마지막 누적 측정값. `measured / partial / unavailable`과 세션 범위·집계 키 |
| `dispatch_usage` | 닫힌 배정 구간의 입력·출력·캐시·추론 측정값, 요청/역할/세션/작업/dispatch 연결, 기준값·종료값·증가분과 원본 행 |

기대값은 배정 구간의 모든 `turn_context`에 대조한다. 중간에 모드가 바뀌면 마지막 값 하나만 보고 통과시키지 않는다. native 시작 요청값이 확인된 경우 그 모델·effort도 별도 검사한다. 작업의 기능 AC 통과, 현재 live 권한, 실제 승인 허용 여부는 이 결과로 판정하지 않는다.

## 연결과 개인정보 경계

- `session_meta`의 ID·cwd·`originator=orca_desktop`·`source=vscode`를 확인한다. 다른 공급자·별도 자동 승인 검토 세션은 거부한다.
- 사용자 메시지의 Orca 배정 머리말에서 task ID와 조율 명령의 dispatch ID를 연결한다. 작업 본문에서 단순히 언급한 ID는 배정 근거로 쓰지 않는다. 선택 snapshot은 task/dispatch와 구조화 채팅의 `processIncarnation`까지 대조한다.
- 문서화한 머리말·메타데이터 형식만 지원한다. 같은 배정이 여러 번 나타나거나 경계를 구분할 수 없으면 실패한다. 후속 Orca 배정의 직전 context부터는 앞 작업에 포함하지 않는다. 머리말 없는 수동 후속 대화의 독립 업무 귀속은 판정하지 않는다.
- 결과에는 필요한 메타데이터만 저장한다. 요청 본문·도구 출력·내부 추론·인증 설정 원문은 복사하지 않는다. 입력 파일을 JSON으로 읽어 구조를 검사하는 과정과 본문 저장을 구분한다. 이 검사는 원본의 암호학적 진위를 증명하는 기능은 아니다.
- 원본은 수정하지 않는다. 읽는 동안 변경·잘못된 JSON·중복 키·비정상 수치를 구분한다. 세션 최대 128 MiB, 한 행과 선택 snapshot 최대 8 MiB이며 실행 중 계속 바뀌는 파일은 일관된 snapshot으로 인정하지 않는다.
- [인계 도구의 비공개 경로 검사](harness.md)를 재사용한다. 저장소·대상 프로젝트·Git 안의 출력, 공개 권한 디렉터리, 출력 경로 symlink를 거부한다. 새 디렉터리 0700·파일 0600, 기존 파일 덮어쓰기 금지다. 새 관측은 다른 출력 파일에 저장한다.

## 사용량과 반환 코드

`event_msg.token_count.info.total_token_usage`의 마지막 유효 값을 한 번 기록한다. 누적 이벤트를 합산하지 않는다. 입력·출력·캐시·추론 세부값은 검증하며, 누락·감소·상충을 숨기지 않는다. 사용량만 없다고 유효한 모드 검사를 실패시키지는 않고 `usage.status`를 별도로 확인하게 한다.

기존 `usage`는 `scope=session_cumulative`, `task_attributed=false`로 유지한다. 여러 배정이 같은 세션을 쓰면 이 누적값을 서로 더하지 않는다. 조율자·자동 승인 검토 사용량도 별도이며 작업 전체 비용으로 보고하지 않는다. [사용량 해석](execution-records.md)을 따른다.

### 배정 구간의 사용량

`scripts/dispatch_usage.py`는 다음 근거가 있는 한 배정을 `dispatch_usage.scope=dispatch`로 기록한다.

1. 같은 native `turn_id`의 `task_started`와 `task_complete` 사이에 정확히 하나의 생성된 Orca 배정 머리말이 있다. 중첩·ID 재사용·미종료·중단·머리말 없는 후속 턴은 귀속하지 않는다.
2. 이전 턴의 마지막 유효 누적값을 기준으로 사용한다. 첫 턴은 상속 표시가 없고 첫 증가분이 `last_token_usage`와 일치할 때만 0 기준을 인정한다.
3. 각 누적 증가분을 원본 `last_token_usage`와 대조한다. 같은 누적 통지는 중복 합산하지 않는다. 감소·누락·상충·턴 밖 측정이 있으면 `unavailable`과 이유를 남긴다. 없는 측정을 0으로 만들지 않는다.

명시적 `event_msg.token_count`의 `info:null` 통지는 내부 측정 관측에만 `explicit_info_null=true`와 기존 행·시각을 보존한다. 닫힘·배정·메시지 연결이 검증된 native 턴 안에서 배정 이후 첫 실제 카운터 앞의 연속된 이런 통지만 비카운터로 취급한다. 원본이나 이전 턴의 기준값 후보를 필터링하지 않는다. 첫 실제 카운터는 기존 0/이전 턴 기준값에서 누적 차이와 `last_token_usage`를 대조하며, 숨은 증가분이 있으면 불일치로 거절한다. 전부 null이면 `missing_dispatch_usage` 등 기존 기준값 검사에 따른 미측정이며, 측정 0은 유효한 명시적 0 카운터로만 인정한다.

`info` 누락·빈 객체·객체가 아닌 값·부분 누적/last 값·잘못된 수치는 이 예외에 포함하지 않는다. 유효 카운터 이후 null, null/잘못된 이전 기준값, 배정 전이나 턴 밖 통지도 계속 거절한다. 원래 배정의 선택 구간과 v4 followup/조율자 경로는 같은 `measure_window` 검사를 사용하며 공개 schema와 정상 관측 형식은 유지한다. 이 호환성은 실제 과거 기록의 복구·수입 또는 비용 절감을 입증하지 않는다.
4. 작업 중 추가된 사용자/조율 메시지는 원본 metadata에 같은 native `turn_id`가 명시된 경우 그 구간에 포함한다. 메시지 본문의 발신자 주장으로 연결하지 않는다. 서로 다른 논리 요청을 한 native 턴에서 나누는 기능은 없다.

성공하면 `measurements`에 입력·출력·합계와 제공된 캐시 입력·추론 출력을 저장한다. 캐시·추론은 포함 관계이며 합계에 다시 더하지 않는다. 선택 세부값이 없으면 null이다. `increments`는 원본의 확인된 카운터 증가분이며 파일 읽기/검색/명령별 토큰이 아니다.

조율자의 요청 ID·역할까지 연결된 성공 기록만 `task_attributed=true`다. `measurement_key`는 물리 세션과 native 턴에 기반하므로 다른 파일·요청 이름으로 같은 구간을 다시 읽어도 변하지 않는다. 여러 기록을 합칠 때 이 키로 중복을 확인해야 한다. 구간 측정 성공과 요청 연결, 프로필 검사 성공은 서로 다른 상태다.

이 수집기는 검증자를 포함한 각 역할의 하위 배정별 비공개 JSON을 만든다. [DB 수입과 요청/역할 집계](trace-usage.md)는 별도 연결기가 담당하고 기존 actor 값은 보존한다. 배정 ID 없는 [조율자 단일 턴](coordinator-usage.md)은 별도 명시 연결을 사용한다. 여러 native 턴에 걸친 한 배정, 다른 공급자, 개별 도구별 귀속, 조율자·별도 자동 승인 검토자의 전체 수집은 지원하지 않는다. 이미 존재하는 누적 기록이나 원본 세션을 수정하지 않는다.

| 종료 코드 | 의미 |
| --- | --- |
| 0 | 입력 연결·저장 성공. 지정한 검사가 있다면 통과; 없으면 `not_requested` |
| 1 | 연결·저장은 성공했지만 기대값 불일치 또는 필요한 실제값 미확인. 결과 JSON은 보존 |
| 2 | 입력 형식·ID/프로젝트/배정 연결·저장 오류. 성공 기록으로 취급하지 않음 |

stdout은 저장 경로와 검사/사용량 상태만 반환한다. 전체 메타데이터는 선택한 비공개 파일에서 확인한다. 오류에 원문 내용을 그대로 출력하지 않는다.

## 명시적 worker 응답 레코드 선택 (v5/v6)

`WORKER-RESPONSE-USAGE-001`의 opt-in은 `accounting_source="token_usage_record"`만 지원한다.
기본 `read_session`·`inspect_session`·CLI·hook·config와 저장된 v1–v4는 기존 의미를 유지한다.
`token_count`가 없거나 모순되어도 자동 전환·두 계열 합산·과거 마이그레이션은 하지 않는다.

Python API는 다음과 같다. `worker_snapshot`은 이미 확보한 공식 형태의 worker-show JSON **파일의
canonical 절대 경로 문자열**이며 JSON 객체나 호출자가 주장한 해시를 받지 않는다.

```python
record = native_record.inspect_session(
    project, session_file, session_id, task_id, dispatch_id,
    request_id=request_id, role="backend", worker_snapshot=worker_snapshot,
    accounting_source="token_usage_record", operation_evidence=operation_evidence,
    selected_interval=selected_interval,
)
```

`operation_evidence`의 정확한 키는 `operation_id`, `operation`, `root_actor_id`다. `operation`은 기존
등록의 `bound`/`released` operation이며 request/task/dispatch/run과 plan의 project/agent 및
`usage_collection.actor_id/role`을 보존한다. role은 coordinator가 아니어야 한다. run ID, native session ID,
Orca process incarnation은 서로 다른 값이다. snapshot의 dispatch/task/agent와 **원래 배정** incarnation을
대조하며 effective launch가 없으면 unavailable로 남긴다.

원본은 정확한 `selected_interval` 네 키 `native_turn_id,start_line,assignment_line,end_line`을 요구하고
v5 `dispatch`를 만든다. 후속은 이 인자 대신 기존 `validate_worker_followup_binding`의 명시적
`followup_binding`을 주어 v6 `worker_followup`을 만든다. 두 인자를 함께 주거나 둘 다 생략하면 거부한다.
후속 binding은 같은 operation/원래 assignment의 행·메시지 SHA와 선택 턴의 모든 사용자 메시지를
순서대로 묶어야 한다. assignment 외 사용자 메시지는 선택 턴으로 명시 라우팅되어야 한다.
열림·중단·상속·중복/겹친 경계·불명확한 귀속·다른 소유자는 측정하지 않는다.

같은 선택을 CLI로 저장한 뒤 기존 importer에 전달하는 단일 수동 절차는 다음과 같다. 모든 경로와 ID는
가상 예시다. 세 입력 JSON은 호출자가 실제 등록과 원본에서 준비하며 이 명령은 native 조회를 하지 않는다.

```sh
python3 scripts/native_record.py \
  --project /example/project --session-file /example/sessions/worker.jsonl \
  --session-id session_example --task-id task_example --dispatch-id ctx_example \
  --request-id request_example --role backend \
  --accounting-source token_usage_record \
  --operation-evidence /example/private/operation.json \
  --worker-snapshot /example/private/worker-show.json \
  --selected-interval /example/private/original-interval.json \
  --output /example/private/original-v5.json
```

후속 선택에는 위 명령의 `--selected-interval`만 `--followup-binding /example/private/followup.json`으로
바꾼다. binding/operation JSON은 각각 1 MiB 이내이며 중복 키·비유한 숫자를 거부한다. 출력은 기존
비공개 목적지 규칙의 exclusive 0600 파일이며 덮어쓰지 않는다. `trace_usage.import_usage(store, filename)`는
등록 actor를 기본 소유자로 쓰며 명시 override도 같은 actor만 허용한다. source/worker 파일을 다시 열지 않는
직접 import와 이벤트 JSON/JSONL 복원은 구조·현재 DB 소유권·물리 중복을 같은 트랜잭션에서 검증한다.
메타데이터 top-level의 family/pin과 `dispatch_usage.worker_snapshot_evidence`가 일치해야 한다.
이벤트에 보존된 nested pin은 필수이며 optional evidence collection을 제거해도 사라지지 않는다.
정확한 replay는 사용량을 추가하지 않고, 충돌은 기존 행을 보존하며 거부한다. 새 variant는 profile을 만들지 않는다.

원본 reader는 전체 파일 128 MiB·행 8 MiB를 유지하며 coordinator 전용 projection을 사용하지 않는다.
선택 terminal까지의 실제 session prefix에서 최대 8,193 응답과 16,384 경계, 전체 metadata 8 MiB를 허용한다.
모든 응답의 여섯 카운터(캐시 쓰기 포함), 안전 정수·합·부분집합·응답 ID·시간과 turn/thread 누적을
실제 경계로 재생한다. genuine predecessor 또는 첫 세션의 입증된 zero만 쓰며 sentinel이나 수치를 만들지 않는다.
기존 다섯 필드 측정 합계와 물리 key/절대 interval, 원래 assignment prefix anchor를 보존한다.
legacy session-cumulative 사용량은 새 metadata에서 unavailable이다.

snapshot 입력은 프로젝트·공통 저장소·Git 밖의 기존 현재 소유자 private0700 디렉터리 안에 있는
단일 링크 regular0600 파일이어야 한다(최대 8 MiB). symlink·hardlink·경로 정규화·중복 키·비유한 수·깊이64 초과와
읽기 중 identity/내용 변경은 거부하며 입력을 생성·수선하지 않는다. 이는 일반 readonly native source의
0644/부모0755 호환성과 별개이며 실제 경로를 chmod하지 않는다.

수동 프로그램 hook은 `collect(config, payload, attempts=5, delay=0.5, *, accounting_source=None,
worker_snapshot=None)`와 동일한 `_collect` keyword를 지원한다. 실제 받은 genuine Stop, 현재 등록 actor/root,
선택 operation과 snapshot을 검증한 뒤 **첫 durable receipt-v2**에 family와 전체 immutable pin을 저장한다.
pending-before-measurement, snapshot intent, collected 모두 pin을 유지한다. 새 family 재호출은
`accounting_source="token_usage_record"`를 다시 명시해야 하고 `worker_snapshot=None`이면 이미 고정된 경로를
재사용한다. recovery.retry는 저장된 family/path를 전달하며 native 탐색이나 legacy intent 변환을 하지 않는다.
collected replay와 recovery status도 snapshot·원본 prefix·등록/operation/config를 새로 확인한다.
새 family의 후속 hook에는 기존 forward authorization과 genuine 원본 **v5 Stop anchor**도 필요하다.
수동 v5/v6 측정은 Stop을 만들지 않으며 hook의 원본 영수증을 대체하지 않는다.

설치된 Stop의 새 operation 자동 선택·공식 원문 취득·대기/복구는
[자동 응답 수집 절차](completion-hook.md#새-operation의-자동-응답-수집-v5v6)를 따른다.
선택하지 않은 기존 operation과 이 수동 API의 계약은 유지한다.
이 로컬 provenance와 digest는 인증된 native 증명이 아니다. 구조 복원은 새 source 검증과 다르며,
실제 source 적격성·Stop 수신·worker 종료·DB 사본/실제 수입과 기존 행·정책 복원은 조율자가 별도 확인한다.
전체 요청/앱 사용량이나 절감 효과를 보장하지 않는다.

이 명시 경로는 두 실제 종료 worker 원본에서도 공식 snapshot의 배정 identity와 응답·카운터를
대조했다. DB 사본의 JSON/JSONL·이벤트 단독 복원, 실제 사용량 DB 수입과 중복 없는 replay,
기존 행 보존을 확인했다. 기본 legacy 계열의 기존 실패는 그대로 남으며, 이 검증이 새로운
Stop을 생성하거나 설치 hook의 자동 수집·전체 요청 사용량을 인증한 것은 아니다.

## 검증과 남은 범위

```sh
python3 -m unittest discover -s tests -p test_native_record.py -v
python3 -m unittest discover -s tests -p test_dispatch_usage.py -v
```

가상 기록으로 연결 불일치·자동 검토 세션 제외·모드 변경·미측정·누적 중복·후속 배정·개인정보 제외·비공개 저장과 CLI 반환 코드를 검사한다. Codex CLI 0.167.0의 보존된 실제 기록에서 대신 승인 적용과 과거 사용자 승인 불일치도 재현했고, Orca 1.4.256의 해당 종료 worker snapshot으로 시작 요청값 연결을 확인했다. 새로운 버전이나 다음 실제 위임의 형식은 다시 확인해야 한다.

보존된 실제 기록에서는 첫 배정·같은 세션의 후속 배정을 원본 누적 구간과 대조했고, 종료 worker의 [완료 처리기](completion.md) 호출·재호출로 저장과 replay를 확인했다. 이 기존 관측의 자체 회귀와 구간 대조는 위 신규 명령의 독립 재검토와 별도 근거다. 새 명시 캡처의 계정 경로 연결·실제 수입은 위 범위에서 확인했으며, 전역 hook과 다른 공급자의 native 어댑터는 남아 있다. 결과는 trace bundle 자체가 아니므로 `import-usage` 연결기를 사용한다. 상세 우선순위는 [개선 목록](harness-roadmap.md)을 따른다.

optional worker snapshot의 요청값과 `launch_effective` 및 턴 컨텍스트 관측의 구분·화면 연결은 [프로필 가이드](execution-profiles.md)를 따른다. 효과 단계가 없는 오래된 snapshot은 unavailable이다.

The optional Python `selected_interval` keyword selects the exact original generated-assignment closed interval (`native_turn_id,start_line,assignment_line,end_line`). Default inspection retains later-unbound ambiguity. The finite request collector supports explicit all-message worker followup binding separately as v4; no new dispatch is generated and no raw messages are archived. See [request usage collection](request-usage-collection.md) for activation, trust and bounds.
