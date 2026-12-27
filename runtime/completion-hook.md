# Orca·Codex의 완료 시 토큰 수집 연결

조율자가 등록한 배정만 대상으로 Codex의 `Stop` 이벤트에서 기존 [수집기](native-record.md)와 [SQLite 연결기](trace-usage.md)를 호출한다. 수집기는 원본의 닫힌 native 턴·생성된 Orca task/dispatch 머리말·측정 증가분을 다시 확인한다. 모델의 자기 보고 토큰이나 터미널의 `done` 표시를 합계로 사용하지 않는다.

응답 레코드 family의 v5/v6는 [명시적 선택과 receipt-v2 계약](native-record.md#명시적-worker-응답-레코드-선택-v5v6)을
따른다. 수동 API와 별도로 아래 [새 operation의 자동 응답 수집](#새-operation의-자동-응답-수집-v5v6)을
명시 선택할 수 있다. 기존 기본 경로와 v1 영수증은 유지한다.

## 지원 계약과 활성화 상태

2026-11-12 확인: Orca 1.4.256의 공식 플러그인 `agent.status.changed`는 터미널 상태 이벤트이며 structured worker의 확정 완료·원본 사용량 경로를 제공하지 않는다. 이를 전역 완료 hook으로 대체하지 않는다. Codex CLI 0.167.0 설치를 확인했고, [OpenAI Docs의 hook 계약](https://learn.chatgpt.com/docs/hooks)은 `Stop`에 session_id·turn_id·cwd·transcript_path를 제공한다. 원본 형식은 안정 API가 아니므로 기존 파서와 지원 출처 검사는 유지한다. [Orca host API](https://github.com/stablyai/orca/blob/main/docs/reference/plugin-host-api.md), [Orca hook 가이드](https://orca.dev/docs/agents/hooks-memory)도 함께 확인한다.

등록된 로컬 Orca structured Codex 작업 한 건에서 프로젝트 hook 설치·공식 UI의 정확한 정의 신뢰·실제 Stop 발생·자동 SQLite 수입을 연결해 확인했다. 조율자와 worker는 수집기를 수동 호출하지 않았고, hook이 받은 원본 경로의 세션/배정/턴 ID·snapshot 해시·각 카운터 증가분을 DB 값과 대조했다. 이는 한 환경·한 실제 배정의 검증이다.

코드는 명시 config 기반의 opt-in 연결이다. 파일을 배포하거나 문서를 읽었다는 이유만으로 활성화되지 않는다. **프로젝트의 hook 등록·신뢰와 실제 Orca structured worker 이벤트 발생·자동 저장을 별도로 확인해야 한다.** 이 확인 전에는 운영 자동 수집이 검증됐다고 보고하지 않는다. 다른 공급자·원격/Windows·조율자 일반 턴·자동 승인 검토 사용량은 이번 범위에 포함하지 않는다.

## 프로젝트별 준비

1. 대상 요청과 actor를 기존 비공개 SQLite에 등록한다. DB·관리 ledger는 이미 존재해야 한다.
2. [가상 설정](../templates/completion-hook.config.json)을 복사해 프로젝트·같은 조율자의 ledger 파일·DB·별도 비공개 출력 폴더·조율자 ID를 정한다. 설정과 결과는 프로젝트/Git 밖의 비공개 경로에 둔다. 다른 프로젝트의 경로로 자동 대체하지 않는다.
3. 배정 시 [관리 실행기](delegation.md)에 아래 세 값을 함께 전달한다. 누락·잘못된 역할·다른 공급자는 native 호출 전에 거부한다. 기존 배정의 계획은 바꾸지 않으며 새 operation부터 적용한다.

```text
--usage-role backend
--usage-actor-id backend_example
--usage-task-title '서버 구현'
```

이는 token 수치를 입력하는 옵션이 아니다. 완료 시 측정 구간을 연결할 요청·역할·기존 actor·작업명이며 실제 task/dispatch는 native 영수증으로 확인한 ledger 값을 사용한다. opt-in이 없는 배정과 다른 프로젝트의 hook은 수입하지 않는다. 모든 작업이 자동 수집된다는 뜻은 아니다.

4. 검토용 hook 정의를 생성한다. 출력에는 실제 비공개 경로가 포함되므로 공개하지 않는다.

```sh
python3 scripts/completion_hook.py --config /private/path/completion-hook.json --print-hook
```

`--print-hook`은 정의만 출력한다. `.codex/hooks.json`을 설치하거나 신뢰·권한 설정을 바꾸지 않는다. 생성된 정의는 `Stop` command handler 하나로, `async: true`, `timeout: 30`이다. 정확한 Python 실행 파일·수집기·config의 절대 경로를 shell quoting해 실행하며 입력 JSON에서 명령을 조립하지 않는다.

5. 기존 프로젝트 `.codex/hooks.json`과 충돌 여부를 확인하고 해당 handler만 추가한다. 사용자/Orca가 관리하는 전역 hook은 덮어쓰지 않는다. Codex는 여러 출처의 matching hook을 함께 실행한다. 프로젝트 `.codex/` 계층과 새 hook 정의를 공식 UI에서 검토·신뢰한다. `/hooks` 또는 Codex가 제공하는 hook 검토 화면을 사용하며, 해당 화면이 Orca structured chat에서 제공되는지는 실제 환경에서 확인한다. hook 신뢰 우회 플래그·managed 정책 가장·전역 승인 완화는 사용하지 않는다. 새 정의는 신뢰 전까지 실행되지 않을 수 있다.

## 이벤트 처리

선택적 config 필드 `"ignored_session_ids": ["session_example"]`는 명시한 세션의 라우팅 제외만 뜻한다. 생략 또는 빈 목록은 기존 동작이다. 최대 64개이며 기존 identifier 문법(영숫자로 시작, 영숫자·`_.:-`, 최대 200자)의 문자열만 받는다. 중복·NUL·공백·다른 타입은 `invalid_ignored_session_ids`로 거부한다. trim·prefix·wildcard·역할/모델/공급자 추론은 없다. 유효한 전체 Stop 입력과 프로젝트 대조 뒤 정확히 일치하면 작업자 수집기는 `ignored/explicit_session_exclusion`을 반환하고 원본 읽기·재시도·세션 receipt/metadata·DB 수입을 하지 않는다. 별도 등록이 없으면 CLI는 `{}`를 반환하며 제외 세션의 토큰은 미측정이다. 목록에 없는 등록 worker의 잘못된 출처는 계속 오류다.

[조율 턴과 승인 검토 자동 저장](request-measurement.md#승인-검토-귀속과-턴-자동-저장)을 따로 켠 경우에만 CLI가 작업자 제외 판정 후 해당 세션의 전용 DB를 갱신한다. 이 단계의 오류는 고정된 안내만 남기고 작업 진행이나 승인에 영향을 주지 않는다.

이 옵션은 측정 binding에서만 제외한다. 기존 여섯 config 필드와 event·run·plan·snapshot 검증은 그대로 유지하고 과거 receipt/metadata/DB를 고치지 않는다. 기존 collected 영수증은 무관한 제외 목록 추가 후 수집 replay와 복구 점검/재처리가 가능하다. 실제 측정 설정 변경은 계속 충돌이다. 운영 목록 적용은 별도 검토한 한 비공개 config를 백업한 뒤 수행하며 전역 hook/settings를 수정하지 않는다.

- stdin은 최대 1 MiB JSON이며 중첩 깊이는 64단계로 제한한다. ledger·영수증의 컨테이너 형식도 검사하고 JSON 파서의 과도한 중첩 오류를 경고 경로로 처리한다. `Stop`·정확한 ID·절대 경로·stop 상태 형식과 유한 숫자를 검사한다. 마지막 응답·권한·모델 등의 원문 필드는 보관하지 않는다.
- 작업자 수집은 hook이 제공한 **한 원본 파일**만 읽으며 세션 폴더를 탐색하지 않는다. session_meta의 Orca 출처·session ID·cwd를 대조하고 task/dispatch에 맞는 opt-in ledger operation을 찾는다. ledger 조율자·프로젝트·Codex 공급자·수입 역할을 확인한다.
- 비동기 hook이 native `task_complete` 기록보다 먼저 도착할 수 있다. 등록 영수증과 원본 flush를 각각 최대 5회, 0.5초 간격으로만 확인한다. 별도 서버·상시 감시·추가 모델 호출·Orca inbox polling은 없다. 맞는 배정이 없으면 ignored, 등록된 턴이 닫히지 않거나 측정 근거가 없으면 pending이며 DB에 0 토큰을 넣지 않는다.
- session/turn별 잠금과 입력 바인딩을 사용한다. 배정·계획은 pending 단계부터 고정한다. DB 수입 전에 event/config·operation identity/plan·snapshot/hash를 담은 복구 가능한 intent를 먼저 영수증에 보관하고, snapshot 파일과 기존 `import_usage`를 순서대로 처리한다. 원본 snapshot 파일을 쓰기 전 중단돼도 intent에서 복원하며 해시·계획이 바뀌면 거부한다. 저장 뒤 영수증을 남기며 파일/DB 중간 실패는 같은 입력으로 재시도한다. 성공 replay에서도 snapshot 해시와 operation 바인딩을 확인하고 멱등 수입한다.
- stdout은 JSON만 반환하고 작업 계속/중단/권한 결정 필드는 출력하지 않는다. 실패 시 경고를 반환하며 작업을 재실행하거나 자동 승인하지 않는다. pending/실패는 미수집으로 보고한다. DB 충돌·잘못된 출처는 재해석해서 성공으로 바꾸지 않는다.

직접 재시도할 때도 보관한 동일 Stop payload를 stdin으로 전달한다. 다른 세션·경로·설정·run·계획으로 기존 영수증을 덮어쓰지 않는다. intent 없이 남은 고아 metadata 파일은 자동 채택하지 않고 명시 점검을 요구한다. 원본이 없거나 형식이 바뀐 경우 명시 점검이 필요하다. source 또는 ledger가 바뀐 상황을 자동 복구한다고 가정하지 않는다.

## 토큰 완료와 업무 완료의 구분

정상 Stop 오류는 종료 0과 `{"systemMessage":"Usage collection failed: source_unavailable"}`처럼 고정 reason만 출력한다. 기존 분류기의 `session_identity_or_project_mismatch`, `source_assignment_rejected`, `invalid_completion_hook_config` 등과 `collection_database_error`/`collection_storage_error`를 사용하며 미지 오류는 `unknown`이다. 예외 원문·경로·ID·입력은 출력하지 않는다. 단계 추적은 선택적 진단 저장과 독립적이므로 저널 포화/사용 불가에도 동일하게 분류한다. pending 경고는 별도이며 `--print-hook` 실패는 안전한 reason을 stderr에 쓰고 종료 2다. 진단 용량 128은 별도 제한으로 유지하고 기록 삭제·회전·초기화로 우회하지 않는다. 이전 실제 경고의 정확한 역사적 원인은 증명되지 않았다.

`Stop`은 프로세스 종료나 기능 AC 통과를 뜻하지 않는다. 이 경로의 `worker_exit_verified=false`, `task_acceptance_evaluated=false`를 유지한다. [기존 완료 처리기](completion.md)의 정확한 worker 종료 확인·프로필 확인·수용/보관·기본 Y 정리 정책은 별도로 적용한다. 이미 수집한 물리 구간은 같은 수치를 다시 수입해도 요청 합계에 중복으로 더하지 않는다.

Codex는 세션 종료 때 미완료 background hook을 취소할 수 있다. 갑작스러운 종료·신뢰 미승인·출처 누락·짧은 배정의 영수증 race·다중 작업/후속 턴의 모호한 귀속까지 완전 수집한다고 보장하지 않는다. 마감 시 해당 배정의 영수증·측정 이벤트 유무를 확인하고 기존 명시 수집 경로로 보완한 사실을 구분해 보고한다.

## 기록 범위와 개인정보

hook 정의에는 실행 명령·비공개 config 경로·비동기/제한 시간이 들어 있다. config에는 프로젝트·ledger·DB·결과 경로와 조율자 ID가 들어 있다. 저장된 측정/근거에는 작업명·세션/배정 식별자·원본 파일 경로·해시와 정규화한 실행 프로필도 포함된다. 경로에 사용자명이 들어갈 수 있으므로 개인정보가 전혀 없는 자료라고 표현하지 않는다. 모두 비공개 기록 정책으로 보관하며 실제 hook 등록 파일은 개인 절대 경로가 있어 Git에서 제외한다.

현재 수집 스키마는 입력·출력·캐시 입력·추론 출력·총 토큰 다섯 항목이다. 원본이 추가 카운터(예: `cache_write_input_tokens`)를 제공하더라도 자동으로 기존 필드에 섞지 않는다. 미지원 항목과 도구별 읽기 토큰 등 미측정 세부값은 별도 범위다. 캐시 입력은 입력의 부분값, 추론 출력은 출력의 부분값이며 총합에 재가산하지 않는다. 실제 검증 측정값과 원본 경로는 비공개 보고서에 남기고 공개 예시의 값으로 재사용하지 않는다.

등록된 배정별 수집 상태 점검과 한 건 재처리는 [복구 도구](completion-recovery.md)를 사용한다. replay도 현재 원본의 측정 구간·baseline/증가분·context·배정을 보존 snapshot과 대조한다. 변경된 카운터나 재검증할 수 없는 원본을 오래된 측정값으로 재수입하지 않으며, 유효한 후속 배정 추가는 허용한다. 영수증 확인은 전체 턴 수집 완료를 뜻하지 않는다.

## 영수증 이전의 호출 관찰

정상 hook CLI 호출은 v1 config를 검증한 뒤, stdin 읽기·해석과 원본·등록 검사 전에 비공개 `directory/invocations/`의 현재 구간에 진입을 기록한다. 기존 `observations.json`은 읽기 전용으로 보존한다. 새 config 필드나 설치·신뢰 변경은 필요하지 않으며 생성되는 hook 정의·command·async·timeout은 그대로다. import, `--help`, `--print-hook`, 직접 `collect()` API 및 복구 도구의 재처리는 호출 관찰을 만들지 않는다. config 검사는 디렉터리를 생성하지 않는다.

관찰은 `entry → payload → source → registration → collection`의 각 첫 진입과 마지막 outcome을 기록한다. 기존의 유한 재시도는 반복 단계 기록을 추가하지 않고, 오류 outcome에는 마지막으로 시도한 단계를 남긴다. outcome은 `started/collected/ignored/pending/error`, category는 `none/input/source/registration/collection/internal`이다. reason은 코드에 열거된 고정 집합만 허용하며 알 수 없는 오류는 `unknown`이다. JSON 해석·깊이·크기, 원본 identity/크기, 등록 ledger 오류 등 영수증 이전 실패를 구분한다. 마지막 `started`만 있으면 `incomplete`이며 현재 실행 중인지, 중단됐는지, 관찰 저장이 실패했는지는 확정하지 않는다. `pending`은 호출 처리는 돌아왔지만 측정 수집은 미완료라는 뜻이다.

`source` 단계에서는 `FileNotFoundError/NotADirectoryError`를 `source_unavailable`, `PermissionError`를 `source_access_denied`, `IsADirectoryError` 또는 정확한 `session_not_regular_file`을 `source_not_regular`로 분류한다. 기존 파서의 고정 코드 `unsupported_assignment_header/ambiguous_assignment_header`는 `source_assignment_rejected`, `multiple_session_meta/duplicate_json_key/nonfinite_json`은 `source_parser_rejected`다. 예외의 경로·메시지 일부를 추출하지 않으며 동적 줄 번호가 붙은 코드와 미등록 오류는 `unknown`으로 남긴다. 이 제한된 분류는 새 관찰에만 적용하고 원본 파싱·귀속·사용량 계산이나 과거 `unknown`의 원인을 바꾸지 않는다.

점검 결과는 version 1과 기존 호출·기록 형식을 유지한다. v2 파일은 한 줄에 `version=2`, 무작위 호출 `id`, 호출 내 `index`(0–5), 기존 `record`, 앞의 네 필드에 대한 `sha256`만 넣는다. record는 phase/outcome/category/reason이며 이벤트 검증 뒤 session/turn 쌍의 SHA-256 `event_key`만 추가할 수 있다. stdin·응답·작업명·환경 값·원본/오류 경로·임의 예외 메시지·사용량은 기록하거나 진단 출력하지 않는다. 원본은 기존 수집기만 읽으며 크기·identity·닫힌 턴·귀속 검사는 유지한다. 관찰의 `collected`는 수집기의 반환값을 기록한 **로컬 주장**이며 genuine Stop, 영수증 검증, DB 사용량, worker 종료, 업무 수용이나 진위의 증명이 아니다.

### 128건 단위로 기록 보존

- 첫 구간은 기존 `observations.json`(v1, 읽기 전용)과 `events-v2.jsonl`을 합쳐 128건이다. 129번째 호출부터 `events-v2-0002.jsonl`을 배타 생성하고 이후 같은 방식으로 32번째 구간까지 이어 쓴다. 구간이 바뀌어도 진행 중인 호출은 처음 진입한 구간에 남은 단계를 쓴다.
- 한 저장 디렉터리에 최대 4,096건을 보존한다. 자동 삭제·덮어쓰기는 없다. 전체가 차면 새 호출의 진단만 생략한다. 이미 진입한 호출의 기록과 사용량 수집은 계속할 수 있다. 이전에 누락된 호출은 복원하지 않는다.
- 호출당 최대 6개 기록, record JSON은 512바이트, v2 한 줄은 개행 포함 1 KiB, 파일당 최대 768줄·768 KiB다. v1 최대 512 KiB를 포함해 최대 24.5 MiB다. 빈 `writer.lock`을 포함해 파일은 최대 34개다. 각 파일은 크기·소유권·일반 파일 여부·링크 수를 확인하고 한도+1바이트 이내로 읽는다.
- 구간 번호가 끊기거나 앞 구간이 덜 찼거나 호출 ID가 중복되면 새 기록을 중단한다. 같은 호출에서 이전 구간을 다시 열 때도 잠금과 파일 검사를 거친다. 쓰기 대상과 첫 구간은 다시 해석하고, 나머지는 내용 해시가 일치할 때만 그 호출에서 확인한 ID 목록과 주의 상태를 재사용한다.

경로는 최대 256개 구성요소를 `O_NOFOLLOW`로 열고, 생성도 열린 부모에 대한 상대 `mkdir`만 사용한다. 새 디렉터리/파일은 0700/0600이다. 기록자는 디렉터리 inode·그 안의 lock 파일·열린 v2 파일을 비대기로 잠근다. v2 파일은 `O_APPEND`와 no-follow로 한 번 열어 그 **동일 descriptor로 기존 내용을 읽고 검증한 뒤** 최대 한 줄을 한 번 추가한다. 새 파일은 배타 생성하며, 최종 검증 뒤 다른 pathname을 다시 열거나 임시 파일을 승격하지 않는다. replace/rename/unlink/truncate는 기록·오류 정리에 사용하지 않는다. 정상 append는 앞의 모든 바이트를 유지하며 파일과 디렉터리를 fsync한다.

원자성은 **완전한 기록을 해석하는 규칙**으로 한정한다. 마지막 개행·엄격한 JSON 스키마·체크섬·연속 순번·유효한 단계 상태가 모두 맞는 줄만 완전한 기록이다. OS 쓰기가 찢어지지 않는다고 보장하지 않는다. 짧은 쓰기는 재시도하지 않고, 부분 꼬리·체크섬 불일치·읽는 동안 변경된 파일은 `attention_required`로 처리한다. 이전의 유효한 바이트는 그대로 남지만 잘못된 저장소를 잘라서 성공 목록으로 반환하지 않는다. 자동 절단·수리·재수입은 없다. 체크섬은 인증 수단이 아니며 임의의 동일 소유자 변조를 인증하거나 방지한다고 주장하지 않는다.

v1은 자동 이동·재작성·삭제하지 않고 읽기만 한다. v1만 있는 경우에도 기존 출력 의미를 유지하며, v1/v2에 같은 호출 ID가 있거나 v2에 중복·충돌 순번이 있으면 합쳐 채택하지 않는다. 이전 v1의 incomplete를 v2에서 소급 완성하지 않는다. 과거 임시 잔여물·예상 밖 파일·잘못된 권한·손상·한도·잠금/IO 오류에는 추가 관찰을 중단하고 저장된 바이트를 보존한다. 이 실패는 수집 결과·stdout·종료 코드나 사용자 턴 제어를 바꾸지 않는다. 빈 v2 파일만 있으면 관찰은 `unknown`이다. 각 IO의 수와 크기는 유한하지만 OS 파일시스템의 응답 시간까지 보장하지는 않는다. 기존 30초 hook 제한은 유지한다.

### 구간별 읽기 전용 점검

기본값은 가장 최근 구간이다. 예를 들어 129번째 호출이 기록되면 기본 조회에는 두 번째 구간의
한 건만 나온다. 첫 128건은 `--segment 1`로 확인한다. 전체 호출 수는 `total_invocations`에서 확인한다.

```sh
python3 scripts/completion_diagnostics.py --config /private/path/completion-hook.json inspect
python3 scripts/completion_diagnostics.py --config /private/path/completion-hook.json inspect --segment 1
```

- `segment`와 `segments`는 선택 구간과 전체 구간 수, `total_invocations`는 모든 구간의 호출 수다. `capacity_reached`는 전체 4,096건이 찼을 때만 참이다.
- `invocations`, `status`와 종료 코드는 선택한 구간 기준이다. 정상 최종 관찰은 `observed`(0), 관찰 부재는 `unknown`(1), 미완료·pending·error는 `attention_required`(1)다. `attention_segments`에는 이런 미완료·pending·error가 있는 모든 구간 번호가 나온다. 최신 구간이 정상이어도 이전 구간에 주의 건이 있을 수 있다.
- 구간 하나라도 손상됐거나 잠금을 얻지 못하면 부분 목록을 내지 않고 주의 상태를 반환한다. 설정 오류나 잘못된 번호 형식·범위는 종료 코드 2다.
- 설정과 기존 DB를 읽기 전용으로 확인한 뒤 진단 파일만 검사한다. 파일 생성, 영수증·ledger 내용·transcript 조회, DB 수입·재처리·재귀속은 하지 않는다. `root_cause=undetermined`와 영수증·사용량·worker 종료·업무 수용 검증 false를 유지한다.

관찰 부재는 미호출의 증거가 아니다. 프로세스 시작·Python/import/인자 처리 실패, 유효하지 않거나 읽을 수 없는 config, 관찰 저장 전 중단·IO 실패·잠금 충돌·capacity는 기록되지 않을 수 있다. config 검증 실패에는 fallback 경로나 환경 값으로 저장 위치를 고르지 않는다. 이전 missing 및 미귀속 영수증을 소급 기록하거나 이번 배정에 연결하지 않으며 과거 원인은 `undetermined`로 남긴다.

`test_completion_diagnostics.py`는 TemporaryDirectory의 일반 합성 입력과 CLI로 기존 바이트 보존·완전한 이벤트 재구성·부분 프레임 거부·v1/v2 공존·중복/한도/권한/스키마·개인정보·읽기 전용·수집 호환성을 검사한다. 더 이상 쓰지 않는 임시 파일/replace 경합 시험과 과거 실패·통과 증거는 별도 기록에 보존하며 이번 저장 방식의 검증으로 재실행하지 않는다. 정적 검사로 정상 기록 경로에 replace/rename/unlink/truncate가 없음을 확인한다. 합성 테스트는 OS의 실제 torn write나 런타임 Stop 전달 성공 증명이 아니다.

A saved structurally valid measured v1 receipt may reselect its original interval during replay after later append; source counters/context and original operation still revalidate. Failed/unavailable history is not promoted. Unselected legacy operations still require explicit finite manifest selections for later turns. Saved replay does not prove current native exit.

## Forward collection for a new operation

An operator may opt a NEW registered `start/current/codex` assignment into operation ownership before its first launch. Register the request and worker actor under an existing root coordinator in the selected private trace DB, then prepare the existing v1 completion hook config. The worker role must match the registration. The ledger coordinator is a native session identifier, not the DB root actor ID.

Add `--usage-forward-scope operation --completion-hook-config /example/private/hook.json` to the guard start command, together with `--usage-role backend --usage-actor-id example-worker --usage-task-title Example`. This declares that eligible later replies in the original session belong to that same operation/request/actor/role. A new guarded followup assignment needs its own new operation; scope is never inherited or retrofitted. Unmarked business-topic changes remain the operators responsibility; there is no semantic classifier.

API: `prepare_forward_collection(ledger, request_id, operation_id, plan, config_path)` returns a copied plan with `usage_forward`; `usage_collection` retains its three fields. `forward_readiness(..., config_path, reserved=False)` returns registration readiness with `hook_delivery=unverified` and `full_usage_complete=false`. `dispatch_guard.launch` takes keyword-only `completion_hook_config=PATH`, required for an opted plan. Replay must use the identical prepared plan and config. The CLI reconstructs and checks the already pinned scope on replay.

Readiness validates canonical private config/ledger/DB, exact config bytes and project/coordinator/registration. It runs before reservation and again after `before_invoke` immediately before native invocation under existing custody (Controller then ledger for technical launches). Failure makes zero native calls. A failure after reservation keeps launching custody and spent quota: inspect and resolve that state explicitly; do not blindly relaunch or refund it. Config existence does not prove hook installation, trust or delivery.

The first genuine original Stop durably anchors the original measured interval, session, exact source and assignment. Newly opted metadata includes `source_binding` (version 1): the declared Stop path, parser-observed canonical path, session ID and physical measurement key. Saved checks validate this pair without resolving or reading the source; fresh collection/replay reads the exact declared path and verifies the observed path. v4 selection/provenance uses that canonical observed path. Changed alias targets or foreign names refuse attribution. Earlier metadata is not rewritten; legacy canonical-path records remain supported, while earlier failed alias records require separate review. Later delivered closed intervals use existing v4 all-message routing/hash and cumulative-delta validation. A missing original Stop stays pending (`usage_forward_anchor_missing`); no source history is scanned or reconstructed. Foreign sessions, new/ambiguous assignments, changed ownership/config/plan, malformed counters and conflicting evidence refuse attribution. Intent precedes immutable metadata, SQLite import and the collected receipt. Matching manual v4 evidence adds no new token event. Saved source counters are revalidated on retry/DB restoration.

Legacy v1/v4 recovery status is source-free: it validates saved evidence and registered DB usage, not current source freshness or genuine delivery. The v5/v6 path below revalidates its source and snapshot. Opted operation status adds collection scope, unverified hook delivery, the received-closed-Stop boundary and original Stop status (verified/pending/missing). Missing Stop, received pending import and already recorded measurement are distinct. Coordinator/approval/unsupported provider scope and undelivered later turns remain unmeasured, never zero. Stop receipts do not prove worker exit or functional acceptance, and full usage completeness always remains false. Ordinary functional work need not harvest history to close.

New guard option parse errors are private fixed `usage_forward_invalid_arguments`; readiness errors are fixed `usage_forward_*` codes or `usage_forward_readiness_failed`, with exit 2. Hook/recovery parse errors print `Usage collection failed: invalid_arguments` and exit 2. Existing successful no-option output remains unchanged. Diagnostics may classify new reasons as unknown. Inputs retain 1 MiB config, 16 MiB ledger, 128 MiB source/8 MiB line limits; forward readiness/receipt search is bounded to 1000 operations/receipts, bindings to 1000 messages and output to 8 MiB before publication. Metadata is private 0600; configuration/output paths are canonical without links or permission repair; declared source aliases are bound as described above. These are cooperative private IO limits, not hostile-writer protection. No global settings or provider/model defaults change.

## 새 operation의 자동 응답 수집 (v5/v6)

기존 설치·신뢰된 Stop command와 v1 config를 그대로 사용하는 명시 선택이다. 요청과 Orca/Codex worker actor를
같은 비공개 DB의 coordinator root 아래 사전 등록한 뒤 **새** `start/current/codex` 배정에만 다음 옵션을 함께 준다.
기존 승인 범위의 적격 새 작업에는 매번 승인을 다시 묻지 않아도 되지만, 과거 operation이나 실패 이력을 활성화하지 않는다.

```sh
python3 scripts/dispatch_guard.py \
  --project /example/project --directory /example/private/guard \
  start --request-id example-request --operation-id example-review \
  --spec-file /example/private/review.txt \
  --max-active-workers 1 --max-dispatches-per-request 6 \
  --usage-role verifier --usage-actor-id example-reviewer --usage-task-title Review \
  --usage-forward-scope operation --completion-hook-config /example/private/hook.json \
  --usage-accounting-source token_usage_record
```

계획에는 기존 `usage_collection/usage_forward`와 `usage_response={version:1, accounting_source:"token_usage_record",
root_actor_id:<등록 root>}`가 native 제출 전에 고정된다. config의 정확한 경로·바이트 SHA, 프로젝트·조율자,
현재 actor/role/request/root와 전체 계획을 준비·예약·호출 직전과 재처리에서 대조한다. native 기본 프로필과 동시성 1만
지원하며 기존 technical-design admission도 유지한다. followup/retry **배정**, profile/routing/brief/shared-read/Batch
조합은 지원하지 않는다. 같은 원래 worker가 답하는 후속 native 턴은 genuine v5 Stop anchor가 있을 때 v6로 수집한다.
카운터 오류나 본문으로 family를 추측하거나 두 family를 합산하지 않는다.

guard는 native 영수증과 task/dispatch/run을 먼저 저장한 뒤 동일하게 해석된 CLI로 정확한 로컬
`worker-show --dispatch ID --full --environment local --json` 원문 stdout을 취득한다. 합산 stdout/stderr 8 MiB,
10초와 소유 child의 kill/wait 2초로 제한한다. config의 기존 외부 owner0700 부모 아래 결정적인 이름의 acquiring intent,
시도 기록, 단일 링크 regular0600 원문과 acquired capsule을 exclusive·fsync 방식으로 보관한다. 원문 바이트를 strict reader로
다시 검증하며 성공한 파일은 교체하지 않는다. 정확한 intent/시도가 있는 완전한 원문만 고아 복구할 수 있다.
native 바인딩 없는 unknown/not_started 상태에서는 조회하지 않는다. 취득 실패는 `usage_response_readiness=unavailable`이며
원래 native receipt/state/ID/return code와 슬롯을 보존한다. 취득 때문에 재배정·환불·가짜 종료를 만들지 않는다.

설치 Stop은 family/path 인자를 받지 않고 등록된 선택과 acquired 경로를 찾는다. 먼저 genuine 이벤트·cwd·명시 제외 세션을
검사한다. 한 개의 적격 launching/bound 후보가 있으나 source가 아직 없거나 `session_meta/task_started/context`만 유효하게
기록된 상태라면 **같은 네 필드 이벤트**와 config path/SHA·operation/request/plan hash/selection을 16 KiB 이하 immutable
`.waiting.json`에 먼저 보관한다. cap1은 후보 선택의 근거이며 worker 신원 증명이 아니다. 미일치·변화 없는 반복 읽기·재시도
종료로 비worker라고 판단하지 않는다. 명시한 source의 다른 session/cwd, 유효한 다른 assignment, 검증된 root의 provider-session
기록만 적극적 제외 근거다. 혼합 old/new/unknown 후보·충돌·malformed·닫힌 영구 미일치는 거부한다. 이미 저장한 capsule은
차단된 상태로도 보존하며 다른 operation·새 source·새 이벤트로 돌리지 않는다.

대기는 미측정이다. 정확한 원래 assignment/Orca incarnation·provider session/cwd·native task/dispatch/run·현재 등록 root와
acquired raw pin을 독립 대조한 뒤에만 기존 완전한 receipt-v2 pending을 만든다. 기존 terminal·라우팅·6개 카운터·물리 구간
검증 뒤 snapshot intent → metadata → DB → collected로 진행하며 waiting capsule도 계속 보존한다. 대기 파일은 v5 anchor가
아니다. selected 명시 API도 다른 수동 snapshot으로 대체할 수 없다. collected replay/status는 source·현재 소유권·원문 SHA/inode·
selection/config와 실제 DB event를 새로 검사하며, DB 행이 없거나 위조됐으면 append/repair하지 않는다. 기존 수동 API와
generic restore/물리 중복 방지는 유지하고 explicit completion source로 없는 Stop을 추론하지 않는다.

hook은 최대 5회/0.5초만 읽고 native RPC를 하지 않는다. 취득은 ledger/event 잠금 밖에서 수행하고, 취득 직후 저장된 원래 Stop
한 개만 1회 catchup한다. 남은 대기는 `completion_recovery.py --config PATH status --request-id ID`로 별도 확인한다.
snapshot이 없으면 기존 `dispatch_guard.py --project PROJECT --directory GUARD refresh --operation-id ID`로 한 번 명시 취득
재시도할 수 있다(총 취득 최대 2회). 그 뒤 `completion_recovery.py --config PATH retry --operation-id ID --receipt-key KEY`가
**정확히 저장한 이벤트**를 재사용한다. recovery/hook의 잠금 안에서는 RPC하지 않는다. inventory는 waiting+receipt 합산
1000개, 잠금은 비차단이며 포화·저장 실패를 삭제·교체로 수선하지 않는다. 첫 fsync 이전 실패에는 이벤트 보존 보장이 없다.
일반 readonly source의 0644/부모0755와 최대128 MiB/행8 MiB 계약은 private snapshot 계약과 별개다.

합성 API·Python CLI/native mock 검사와 독립 코드 검토를 마쳤다. 별도로 로컬 structured worker의 실제 설치 Stop에서
original-v5와 동일 작업 followup-v6 자동 수집, 정확한 DB 이벤트, 저장 이벤트의 무증가 replay와 기존 행 보존을 확인했다.
해당 worker의 native 종료·슬롯 반환, config SHA 유지와 원래 정책 복원도 확인했다. 이는 이 명시 선택 경로의 검증이며
다른 설치·지원하지 않는 조합·미전달 Stop의 수집을 증명하지 않는다. 0.14.0 수동 검증과 bootstrap Stop을 새 경로 성공으로
소급하지 않으며 전역 hook·config·provider·권한·서비스를 바꾸지 않는다. 전체 앱 지원·무손실·토큰 절감을 주장하지 않는다.
