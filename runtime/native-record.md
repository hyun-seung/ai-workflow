# Orca·Codex 실행 메타데이터 확인

## 명시한 종료 worker의 source 조회와 캡처

`capture_native_usage.py`는 이미 완료된 **로컬 Orca 구조화 Codex worker 한 개**에만 사용한다. Python API는 `capture(*, project, request_id, role, task_id, dispatch_id, provider_session, codex_binary, codex_home, orca_cli, output, timeout=60)`이며 stdlib만 사용한다. 다음은 가상 경로·ID다.

```sh
python3 scripts/capture_native_usage.py \
  --project /example/project --request-id request_example --role backend \
  --task-id task_example --dispatch-id ctx_example --provider-session session_example \
  --codex-binary /example/bin/codex --codex-home /example/private/codex-home \
  --orca-cli /example/bin/orca --output /example/private/records/worker.json --timeout 60
```

실제 절대 경로와 정확한 식별자를 호출자가 선택한다. 실행 파일·home·project·source의 symlink는 미지원이며 home은 현재 소유자 전용 디렉터리여야 한다. source는 선택 home 아래여야 한다. 출력은 기존 비공개 경로 검사와 exclusive 0600 생성을 사용한다. 기존 출력·원본·DB·ledger·hook·정책을 수정하지 않는다. 실패 stdout/stderr에는 경로·예외 원문을 내보내지 않는다. 종료 0은 메타데이터 저장 성공이며 사용량 측정 성공은 별도로 `status`와 저장 파일의 `dispatch_usage`를 확인한다. 실패는 종료 2다.

공식 `orca orchestration worker-show --dispatch ID --full --environment local --json`의 정확한 task/dispatch와 `lifecycle_io.exited`로 native 종료를 확인한다. 그 다음 유한 `codex app-server --listen stdio://` 자식에 [공식 stdio 프로토콜](https://learn.chatgpt.com/docs/app-server)의 `initialize`, `initialized`, `thread/read`(`threadId` 정확히 지정, `includeTurns=false`)만 보낸다. 목록 탐색·resume/start/fork·모델 실행·socket listener는 없다. 응답의 home·thread ID/cwd/source/originator와 원본의 session_meta를 모두 검사한다. `notLoaded`만으로 종료를 인정하지 않으며 API의 model/effort는 턴 실행 telemetry가 아니다.

총 실행 제한은 기본 60초, 최대 120초이며 정리에는 소유 자식당 최대 2초가 추가될 수 있다. 각 프로세스 stdout+stderr 합계는 8 MiB, JSON 깊이는 64다. 원본은 기존 128 MiB/행 8 MiB 한도를 그대로 적용한다. 오류 시 생성한 자식만 종료·회수한다. notification payload·preview·메시지·도구·추론 원문은 결과에 저장하지 않는다. 필요한 source 해시·행 경계와 worker-show 해시만 provenance로 남기며 임시 worker-show 파일은 제거한다.

원본 읽기는 명시적 `native_record.inspect_session`의 기존 semantics다. 원본 mode 0644를 자동 chmod하거나 복사하지 않는다. 이는 `completion_sources`/`source_preflight`의 owner-only 입력 규칙을 완화하거나 우회하는 Stop 수집기가 아니다. 자동 completion collector·가짜 Stop에 연결하지 않는다. 미지원 앱/공급자·RPC·경로·불명확한 종료는 unavailable이다. 여러 턴/불완전 카운터는 기존 parser가 partial/unavailable로 보존하므로 측정 성공으로 승격하지 않는다.

현대 생성 헤더는 CLI COMMANDS 영역의 실제 `orca orchestration ask/send/task-update` 줄만 읽는다. 설명 문장에 등장하는 옵션은 바인딩하지 않는다. 기존 단순 send 헤더도 유지하며 실제 send의 task/dispatch/from 충돌·중복 선언·잘린 명령과 task 본문 위장은 거부한다.

일부 Orca 계정은 home의 `sessions`를 다른 실제 폴더로 연결한다. 공식 응답이 이 경로를 반환하면 새 캡처 명령은 symlink 미지원으로 실패한다. 자동 연결은 미지원으로 남기고, 운영자가 공식 응답의 정확한 원본·canonical 경로·provider ID와 native 종료를 대조한 경우 아래 기존 `native_record.py --session-file` 명시 경로를 사용할 수 있다. 원본 탐색·복사·권한 변경 없이 선택한 파일 하나만 읽는 절차이며, alias와 실제 source root를 명시적으로 묶는 자동 연결은 후속 작업이다.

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

## 검증과 남은 범위

```sh
python3 -m unittest discover -s tests -p test_native_record.py -v
python3 -m unittest discover -s tests -p test_dispatch_usage.py -v
```

가상 기록으로 연결 불일치·자동 검토 세션 제외·모드 변경·미측정·누적 중복·후속 배정·개인정보 제외·비공개 저장과 CLI 반환 코드를 검사한다. Codex CLI 0.167.0의 보존된 실제 기록에서 대신 승인 적용과 과거 사용자 승인 불일치도 재현했고, Orca 1.4.256의 해당 종료 worker snapshot으로 시작 요청값 연결을 확인했다. 새로운 버전이나 다음 실제 위임의 형식은 다시 확인해야 한다.

보존된 실제 기록에서는 첫 배정·같은 세션의 후속 배정을 원본 누적 구간과 대조했고, 종료 worker의 [완료 처리기](completion.md) 호출·재호출로 저장과 replay를 확인했다. 이 기존 관측의 자체 회귀와 구간 대조는 위 신규 명령의 독립 재검토와 별도 근거다. 새 명시 캡처는 공식 경로 조회를 연결하지만 계정 alias 지원, 전역 hook과 다른 공급자의 native 어댑터는 남아 있다. 결과는 trace bundle 자체가 아니므로 `import-usage` 연결기를 사용한다. 상세 우선순위는 [개선 목록](harness-roadmap.md)을 따른다.

optional worker snapshot의 요청값과 `launch_effective` 및 턴 컨텍스트 관측의 구분·화면 연결은 [프로필 가이드](execution-profiles.md)를 따른다. 효과 단계가 없는 오래된 snapshot은 unavailable이다.
