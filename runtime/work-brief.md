# 제한된 작업 준비와 JSON 검사

## 다음 작업의 비례 처리

현재 AI가 원래 AC·변경 의미·위험·영향받는 UI/데이터/권한 계약으로 범위를 고른다. 줄 수만으로
작다고 판정하지 않는다. 작은 저위험 문구·단일 handler 수정은 직접 수정과 관련 자체 검사로 시작하며,
필요한 독립 판단만 별도 검토한다. 변경 없는 구현의 검증 누락은 [검증 전용 continuation](development-workflow.md#검증-전용-continuation-v1)을
지원 범위에서 사용한다. 여러 계약·흐름에 영향을 주는 복합 개발은 기존 Entry/역할 계획을 유지한다.
현재 동결 요청·한도·엄격 UI/독립 검토 의무에는 소급 적용하지 않는다.

첫 전달은 사용 가능한 최소 흐름과 관련 정상·빈 값·실패/재시도 상태, AC 근거, 남는 제한을 포함한다.
비싼 브라우저 검토 전에 실제 DTO/응답 schema와 fixture를 검사하고 필요한 fault injection 명령·예상
상태·정리 방법을 준비한다. 예를 들어 권한 거절, 빈 응답, timeout/재시도 입력을 결정적으로 만들 수
있어야 한다. 별도 준비 에이전트를 기본으로 추가하지 않으며 기존 구현 담당자가 이 계약을 충족한다.

검사마다 실행 owner 하나를 정한다. 원래 테스트·이미지는 exact ref/hash·snapshot·조건·적용 범위가
유효하면 재사용하고 새 변경·실패·불확실성이 생긴 부분만 다시 실행한다. 작은 문구 수정마다 새
디자이너·전체 재캡처·전체 suite를 요구하지 않지만, 영향받는 상호작용·접근성·시각 판단과 원래
strict gate는 유지한다. 기존 현재 캡처를 새 독립 검토자가 판단하는 것과 과거 판정을 그대로 복사하는
것은 다르다. 제품 결함이면 수정, 증거 누락이면 해당 검증, 도구 실패이면 해당 도구 단계 복구로 연결한다.

[병렬 정책](parallelism.md)의 작업 단위·실제 선행 산출물·파일 소유권·배타 자원·compatible ready 집합과
현재 승인 용량으로 동시성을 정한다. 과거 fixed1이나 역할 관례만으로 edge를 만들지 않는다. 안정된 API
계약의 분리된 backend/frontend와 준비된 fixture/검토 준비는 지원되는 Batch 범위에서 무관한 구현과
겹칠 수 있다. 최종 독립 판정은 완성된 변경 없는 snapshot을 사용한다. ordinary plan 내부는 현재 순차이고
동일 plan의 visual/functional 동시 검토는 미지원이다. Batch v1은 read/read도 배타 경로로 잡고, 새 요청의
명시 v2는 안정된 읽기만 공유한다. 쓰기/읽기 양방향·공유 배타 자원은 계속 충돌하며 같은 ledger의 기존
범위와 한도도 검사한다. 버전·범위·정확한 guard 인자를 유지하고 불가피한 순차 이유를 짧게 남긴다.
선언 검사는 앱 전체 가로채기나 OS 권한 경계가 아니며 실제 native 병렬 실행은 별도 검증 대상이다.

기존 선택적 결과/timing 항목에는 실제 관측한 writing/test/browser/review/coordination/wait의 시작·끝·기간과
근거만 적고 unknown은 null로 둔다. critical path·overlap·queue/tool/user wait·조율 마감을 구분하고 겹친 기간을
더하지 않는다. guard 점유는 추론/코딩 시간의 측정이 아니다. 새 필수 보고서·telemetry·토큰 추정·절감 주장은 없다.

## 선택적 dispatch brief v1

기존 `dispatch_guard.py ... start --spec-file /absolute/task.txt --dispatch-brief /private/brief.json`
경로만 새 준비 기능을 호출한다. local/current worktree의 Codex 신규 start와 명시적인
`--usage-role --usage-actor-id --usage-task-title`이 필요하다. retry/followup, 다른 agent,
새 worktree, routing-choice와의 조합은 예약·native 제출 전에 거부한다. 옵션을 생략하면
기존 동작이다. Entry/reserve와 동결 profile, 사용량 등록, Stop/종료/release 절차는 그대로 필요하다.

manifest는 owner `0600`의 정규 파일이며 공통 root·project 밖에 둔다. 모든 경로는
symlink가 없는 canonical 절대 경로다. 정확한 키만 받는 스키마 예시(가상 값):

```json
{"schema":1,"root":"/example/common","project":"/example/product",
 "consumer":"coordinator-session","task":"preparation-1","request_id":"request-1",
 "operation_id":"operation-1","role":"backend","actor_id":"backend-1",
 "state_dir":"/example/private/workflow-refresh",
 "documents":["AGENTS.md","projects/README.md","runtime/global-workflow.md",
 "runtime/routing-brief.md","runtime/workflow-refresh.md"],
 "observation":"<exact check observation: 64 lowercase hex>",
 "artifacts":[{"path":"/example/private/summary.json","sha256":"<64 lowercase hex>",
 "pointers":["/status","/checks"],"values":false}]}
```

documents는 core를 모두 포함하는 정렬·중복 없는 선택이다. 필요한 역할/스킬 경로를 추가한다.
coordinator가 기존 refresh check → 실제 읽기 → 정확한 observation ack를 먼저 수행한다.
helper는 `workflow_refresh.refresh('check',...)`만 호출하며 ack를 생성하지 않는다.
consumer는 guard의 coordinator ID, project/request/operation/role/actor는 실제 guard 인자와 일치해야 한다.
ack 부재, 다른 binding/선택, deferred 또는 현재 관측 불일치는 실패다. 부모 선언은 자식의 읽기 증거가 아니다.

Python `dispatch_brief.prepare(manifest, *, project, consumer, request_id, operation_id, role,
actor_id, spec_file)`는 `{binding,text}`를 반환한다. 같은 이름의 CLI 필수 인자는
`--manifest --project --consumer --request-id --operation-id --role --actor-id --spec-file`이다.
성공 stdout JSON/exit 0, 실패 stdout `{"error":"brief_..."}`/exit 2이며 private 값·예외 원문을 노출하지 않는다.
주요 코드는 `brief_invalid_input`, `brief_private_required`, `brief_binding_mismatch`,
`brief_refresh_failed`, `brief_ack_required_or_stale`, `brief_source_hash_mismatch`,
`brief_source_changed`, `brief_invalid_task`, `brief_output_limit`, `brief_preparation_changed`,
`brief_invalid_arguments`다. guard 조합 오류는 `brief_unsupported_combination`/`brief_explicit_usage_required`다.

manifest 16 KiB/JSON 깊이 12, task UTF-8 32 KiB, 렌더링 text 64 KiB다. artifacts는 최대 4개,
각 1 MiB이며 owner0600·root/project 밖의 명시된 JSON 파일만 허용한다. 각 1..8개 pointer(최대
512문자), 명시 bool values만 받는다. 기존 work_brief 파일 API의 inspect를 keys=4,
scalar_chars=80으로 호출하고 기존 8 KiB 출력/깊이32/token150000 한도도 적용한다.
문서는 refresh의 최대32개/각256 KiB/총1 MiB 예약 한도를 재사용한다. task·필수 reference는
잘라내지 않고 출력 초과 시 실패한다. 지원 데이터만 생략 표시와 scalar preview를 허용한다.
원본 로그/세션 자동 탐색, 내용의 명령 실행, 전체 문서 삽입은 없다. 민감 정보 자동 탐지는 없으므로
선택한 private JSON과 pointer의 공유 권한은 호출자가 확인한다.

guard plan의 dispatch_brief는 manifest SHA256, caller context/spec 경로, task SHA256,
선택 문서 경로·SHA256, source 경로·SHA256·pointer·values, observation, 정확한 렌더링 SHA256/byte 수를
고정한다. 원래 task 전체와 필수 참조, 추가 자료를 얻는 경로, 별도 지원 데이터가 결정적으로 렌더링되어
기존 native invoke stdin으로 전달된다. 예약 전과 기존 before_invoke 뒤에 다시 준비·비교한다.
초기 오류는 dispatch를 소비하지 않는다. 예약 후 오류는 launching custody를 유지하므로 임의로 해제·재제출하지
말고 기존 guard/native recovery로 확인한다. 동일 operation replay는 두 번째 worker를 제출하지 않는다.
입력 수정 시 아직 예약하지 않았다면 새 refresh task에서 필요한 읽기/ack와 manifest를 갱신한다.
이미 예약했다면 정확한 종료·해제와 승인된 새 operation을 사용한다. 기존 ack를 자동 갱신하지 않는다.

이것은 시점별 준비 검사이며 sandbox 보안, 의미 검증, 앱 입력 가로채기나 workflow 완료 증명이 아니다.
합성/CLI 검사는 실제 worker 사용·토큰 절감 증거가 아니며 실제 native smoke/Stop/usage/종료는 별도 관측한다.

실제 로컬 관측에서는 준비된 전달문과 공식 native Task spec의 일치, 선택 scalar·필수 참조의 수신을
확인했다. 최초 보고서는 크기 한도로 저장되지 않았고, 같은 Task의 공식 retry에서 간결한 보고서 생성과
정확한 종료·Stop·SQLite 수입/replay를 확인했다. retry는 원래 compiled Task를 재사용했으며
`--dispatch-brief`와 retry를 함께 지원한다는 뜻은 아니다. 원래 실패 Dispatch와 미완료 Controller/Entry는
보존했다. 새 개발 체인의 완주나 토큰·시간 절감은 이 관측으로 입증하지 않는다.

관측 보고서는 판정·관측값·실제 신원·근거 참조·누락만 짧게 남긴다. 문서·로그·전달문 전체를 다시
복사하지 않고, 독점 파일 생성 전에 직렬화한 UTF-8 byte 수를 확인한다. 크기 초과는 전달 실패와 구분하며
원래 실패와 사용 횟수를 보존한 공식 복구 절차를 따른다.

네이티브 토큰 실험은 준비 시 공통 criteria와 worker-only 범위, 입력, 모델/effort, 캐시·순서, workflow revision과 알려진 차이를 동결한다. [v3 baseline/candidate 비교](routing-comparison.md)는 서로 겹치지 않는 독립 실행 두 개가 필요하다. 종료 후 정확한 task/dispatch/provider-session을 [명시 캡처](native-record.md)에 전달하고 기존 [trace import/replay](trace-usage.md)를 별도로 실행한다. 미측정 카운터·phase는 null/missing으로 보고하며 전체 작업·조율자·승인 검토 비용과 worker 실험 비용을 구분한다. 과거 단일 턴 브라우저 A/B 시간에서 token interval 두 개를 만들거나 byte를 token으로 환산하지 않는다. 미지원 앱·공급자는 unavailable로 유지한다.

`scripts/work_brief.py`는 명시한 JSON 산출물의 필요한 부분과 준비 선언만 읽는 보조 도구다. 새 launcher·Controller gate·증거 보관 시스템이 아니며 작업 완료, 의미상 영향 범위, 실제 검사 수행이나 증거 진위를 판정하지 않는다. 원문 provider 세션/로그 처리, worker 호출, 네트워크, 파일 쓰기, 디렉터리 탐색은 하지 않는다.

## 사용할 순서

1. 새 요청은 예약 전에 원래 AC, 변경 경로, 영향받는 검사와 제외 이유를 정한다. 현재 Run의 동결된 의무를 축소하지 않는다. 전체 매트릭스 재검사는 변경·실패·새 불확실성이 요구할 때만 선택한다.
2. 필요한 산출물 파일과 JSON pointer를 지정해 구조부터 본다. 큰 JSON 전체 출력, 같은 유효 자료의 반복 읽기와 다른 보고서에 증거 목록을 재귀적으로 복사하는 관행을 피한다.
3. 각 검사를 `fresh / reuse / unverified`로 선언하고 정확한 증거 참조·snapshot·적용 범위를 기록한다. `plan`의 누락을 검토하되 원래 AC에 대한 사람/AI의 의미 판단과 독립 검토는 유지한다.
4. 보존 목록은 `manifest`로 행 수·분류·증가량만 확인한다. 생성 증거 증가 신호가 있어도 기존 보존 의무를 자동 삭제·제외하지 않는다.

## 공통 경계와 API

입력당 최대 4 MiB다. JSON 명령은 중첩 container 최대 32단계, 객체 키를 포함한 token 최대 150,000개다. UTF-8 정규 파일 하나만 지정하며 `manifest --prior`만 두 번째 파일을 허용한다. 최종 경로 요소의 symlink, 비정규 파일, 읽는 동안 확인된 metadata 변경과 잘못된 UTF-8를 거부한다. JSON에는 중복 키, 비유한 숫자(지수 overflow 포함), 잘못된 구문과 lone surrogate 검사도 적용한다. 상위 디렉터리 symlink는 해결될 수 있으며 이 도구는 격리된 filesystem sandbox가 아니다. metadata 대조는 immutable snapshot이나 authenticity를 보장하지 않는다.

stdout은 개행을 포함한 UTF-8 최대 8 KiB다. 모든 명령의 선택적 `--output-bytes 512..8192`로 더 작은 상한을 지정할 수 있으며 기존 명령의 기본 출력은 그대로다. JSON 요약의 목록 출력이 넘치면 끝 항목을 생략하고 `output_complete:false`, `omitted_output_items`에 수를 남긴다. 선택 내부의 키·값 생략은 각각 별도 표시한다. `output_complete:true`는 생성된 요약의 출력이 모두 실렸다는 뜻이며 원본 전체 내용·검증 완료를 뜻하지 않는다. 고정 메타데이터도 담을 수 없는 상한은 오류다. 예상된 입력/옵션 오류는 stdout 없이 exit 2, stderr `work_brief: invalid_or_unsupported_input`이다. 경로·입력 값·traceback을 오류에 넣지 않는다. 유효한 선언의 gap은 exit 0과 `status:gaps`로 반환한다. 자동화는 exit 0을 완료로 해석하지 않는다. CLI 옵션 약어는 지원하지 않는다.

표준 라이브러리만 사용한다. 기존 `native_record`의 중복 키/비유한 상수 거부 패턴을 독립된 작은 함수로 사용해 세션 수집기 import를 피한다. `context_input`은 문서 발췌용이고 `lifecycle_io`는 쓰기·수집 연결을 포함하므로 이 도구에 import하지 않는다.

Python 호출은 `scripts`를 import 경로에 둔 뒤 `work_brief.run(command, path, **options)`를 사용한다. 반환값은 CLI와 동일하게 제한된 JSON 문자열이고 예상된 오류는 generic `ValueError`다. `command`는 `inspect / excerpt / plan / manifest`, 선택 `ui-plan / ui-report`와 아래 `behavior`다. 공통 선택 인자는 `output_bytes=8192`이며 CLI 옵션의 snake_case 이름을 쓴다. `inspect`의 반복 pointer만 `pointers=[...]`이다. 내부 data 함수 대신 이 파일 API를 사용해야 입력 한도가 적용된다. `python3 -B` 또는 호출 환경의 bytecode 비활성화를 사용하면 import cache 생성도 피할 수 있다.

## 행동 관측 자료 점검

`python3 -B scripts/work_brief.py behavior /private/example/observation.json --output-bytes 2048`은
[기존 행동 관측 양식](../templates/workflow-behavior-observation.json)을
[공개 사례](../examples/workflow-behavior-cases.json)와 대조한다. 관측 JSON 외에 이 사례 파일만
읽으며, 근거 참조의 파일·URL이나 세션 원본을 따라가거나 모델·worker를 실행하지 않는다.
입력·출력의 개인정보 경계와 선택적 사용은 [평가 가이드](behavior-evaluation.md)를 따른다.

`checks.criterion`은 해당 사례의 must/must_not/critical_failures 문장과 정확히 대응하며,
must_not의 pass는 금지 행동을 하지 않았다는 선언이다. 중복·알 수 없는 기준/근거 ID는
오류다. 필수 기준 누락, 미확인·해시 없는 근거, native 실행 참조/관측 binding 누락과
판정·critical flag·자체/독립 표기·미측정 사용량의 충돌을 표시한다. 원문 reason·근거 경로는
출력에 복사하지 않는다. 이전 자유 표현 관측은 원본을 보존한 별도 기록에서 명시적으로
대응시켜야 하며 자동 변환·과거 판정 수정은 하지 않는다.

반환 `status`는 inconsistent/incomplete/ready_for_review다. 마지막 값도 **자료가 검토 가능한
형태라는 뜻**이며 실제 행동 통과가 아니다. `behavior_verified:false`와
`references_authenticated:false`는 항상 유지한다. 유효한 자료의 누락·상충도 exit 0이므로
종료 코드만으로 수용하지 않는다. 파일에 실제 실행 내용이 존재하는지와 의미·독립성·출처는
담당자가 확인한다. 작은 일상 작업마다 새 관측 파일·추가 평가자를 요구하지 않는다.

## excerpt

긴 문서·코드·로그를 통째로 출력하지 않고 필요한 텍스트를 제한해 읽는다. 먼저 `rg -n`으로
관련 위치를 좁히며 이미 확인한 같은 snapshot은 재조회하지 않는다.

```sh
python3 -B scripts/work_brief.py excerpt runtime/session-practices.md --line 15 --output-bytes 2048
```

CLI 기본 상한은 2048 bytes이며 기존 명령과 같은 `--output-bytes 512..8192`를 지원한다.
처음에는 `rg -n`으로 찾은 1-based LF 행을 `--line`으로 지정할 수 있다. `--line`과 0이 아닌
`--offset`은 함께 쓸 수 없다. `--offset`은 0부터 시작하는 Unicode 문자 위치,
`--characters`는 원하는 최대 문자 수
(기본 2000, 1..16384)다. 직렬화·이스케이프·메타데이터를 포함한 실제 UTF-8 출력이 상한에
맞도록 본문을 줄인다. 긴 한 줄과 다중 byte 문자도 다음 조회로 진행할 수 있다.

`has_more:true`이면 필요할 때만 반환한 `next_offset`과 `source_sha256`을 각각
`--offset`, `--sha256`으로 전달한다. 해시가 바뀌면 이어 읽기를 거부한다. 해시는 전체 명시
파일의 일치 확인이며 인증은 아니다. `output_complete:true`는 이 발췌의 출력이 완전하다는
뜻이며 파일 전체 읽기·검증 완료가 아니다. 원문을 출력하므로 공유 범위는 호출자가 선택한다.
읽기만 수행하며 경로 탐색·내용 실행·세션 원본 수집이나 앱 출력의 자동 가로채기는 하지 않는다.

## inspect

조회 범위와 출력 잘림의 처리는 [세션 운용](session-practices.md#도구-출력과-누적-문맥-줄이기)을 따른다.

```sh
python3 -B scripts/work_brief.py inspect artifacts/checks.json
python3 -B scripts/work_brief.py inspect artifacts/checks.json --pointer /checks --pointer /status
python3 -B scripts/work_brief.py inspect artifacts/checks.json --pointer /status --values --scalar-chars 80
```

기본은 root 구조만 출력한다. 객체는 type/count와 최대 8개 키 이름, 배열은 type/count이며 자식 값은 확장하지 않는다. scalar는 기본 type과 문자열 길이만 출력한다. `--keys`는 0..16, 키 이름은 64문자까지다. 키 이름 자체도 민감할 수 있으므로 공유 범위를 확인한다. 자동 비밀 탐지는 제공하지 않는다.

값 선택에는 명시적인 `--pointer`와 `--values` 둘 다 필요하다. scalar preview는 문자열이며 `--scalar-chars`는 0..256(기본 128)이다. 잘린 문자 수를 표시하고 숫자도 텍스트 preview로 제한한다. Container는 `--values`를 줘도 요약만 한다.

pointer는 RFC6901 문자열 형식으로 최대 16개, 각각 최대 1,024문자다. `''`는 root, `/a~1b/~0`는 키 `a/b` 아래 `~`다. 배열 index는 `0` 또는 선행 0 없는 양의 정수다. wildcard/재귀 선택이나 URI fragment pointer는 지원하지 않는다. `*`는 객체에서 실제 이름이 `*`인 키만 선택한다. 중복·잘못된 escape·없는 키/index·지나친 한도는 전체 요청을 거부하며 일부 선택만 성공한 것처럼 보고하지 않는다.

## plan

```sh
python3 -B scripts/work_brief.py plan artifacts/preparation.json
```

최소 선언 예시(가상 경로·snapshot):

```json
{
  "version": 1,
  "snapshot": "revision-b",
  "criteria": ["AC-01"],
  "changed_paths": ["src/parser.py"],
  "ui": false,
  "checks": [{
    "id": "parser-boundary",
    "criteria": ["AC-01"],
    "paths": ["src/parser.py"],
    "scope": "입력 크기와 오류 응답",
    "mode": "fresh",
    "reason": "해당 입력 경계가 변경됨",
    "evidence": [{"ref": "checks.json#/parser_boundary", "snapshot": "revision-b"}]
  }]
}
```

스키마는 위 필드와 아래 선택 필드만 받는다. `criteria`는 원래 AC ID의 비어 있지 않은 고유 목록, `changed_paths`는 고유 문자열 목록이다. 각 목록과 `checks`는 최대 128개, 문자열은 최대 1,024문자다. check의 `id`는 고유하고 `criteria`, `paths`, `scope`, `mode`는 필수다. `reason`, `evidence`, `applicability`, `claims_current`는 선택 필드이며 빠졌을 때 필요한 근거가 없으면 gap으로 남긴다. `evidence`는 최대 16개의 `{ref,snapshot}`이며 정확히 `파일명#RFC6901-pointer` 형식이다(`checks.json#`는 파일 root). 경로·참조·snapshot은 선언 문자열로 비교하고 열거나 해시·내용·존재 여부를 검증하지 않는다. source의 wildcard는 거부한다.

- `fresh`: 현재 snapshot의 실제 관찰을 선언한다. 근거가 없거나 다른 snapshot이면 gap이다. 선언만으로 실행 사실을 인정하지 않는다.
- `reuse`: 이유와 정확한 근거를 요구한다. 다른 snapshot이 하나라도 포함되면 범위와 한계를 설명하는 `applicability`가 필요하다. 이는 `historical_qualified_reuse_declared`로 표시한다. 과거 캡처를 현재라고 바꾸는 `claims_current:true`는 모순이다.
- `unverified`: 항상 gap으로 표시하고 검증 범위 충족으로 세지 않는다. 아직 실행하지 않은 예정 검사는 이 모드로 기록한다.

원래 AC/변경 경로에 지원되는 check가 없으면 coverage gap이다. 잘못된 참조·미검증 check를 단순히 매핑했다는 이유로 coverage로 세지 않는다. 출력 위치는 입력 목록의 0부터 시작하는 index로 표시하며 경로·이유·참조 원문을 반복 출력하지 않는다. 모든 선언의 형식이 갖춰져도 `no_declaration_gaps`일 뿐, `workflow_completion`, `semantic_impact`, `evidence_authenticity`는 항상 `not_assessed`다. 누락된 의존성, snapshot 문자열의 진위, 자연어 이유의 충분함을 자동으로 추론하지 않는다.

### UI 선언

`ui:true`이면 아래 `ui_readiness`를 추가한다. 기존 [엄격 UI 계약](development-workflow.md#프론트엔드-선행-계약-plan-v3)의 동결된 차원·viewport/theme/content/state, provenance, 실제 크기·확대 관찰, 독립 검증과 실기기 범위는 그대로 유지한다.

```json
{
  "baseline": {"ref": "baseline.json#/image", "snapshot": "design-a"},
  "data_contract": {
    "status": "ready",
    "evidence": {"ref": "contract.json#/states", "snapshot": "revision-b"}
  },
  "whole_screen": {
    "check_id": "whole-screen-review",
    "independent": true,
    "after_corrections": true,
    "normal_screen": true,
    "capture_mode": "view_existing"
  }
}
```

`baseline`은 정확한 기준 참조, `data_contract`는 현재 snapshot의 준비 증거가 필요하다. 준비가 안 되었으면 `status:unverified`로 남긴다. `whole_screen.check_id`는 `checks`의 지원되는 현재 `fresh` 검토를 가리켜야 한다. 수정 후 전체 정상 화면의 독립 재검토를 필수로 유지하며 `capture_mode`는 `recapture / view_existing`으로 구분한다. 유효한 현재 캡처를 다시 보는 것과 새 캡처를 만드는 것은 다르다. 오래된 이미지 재사용 선언만으로 현재 전체 화면 검토를 대신하지 않는다. 도구는 실제 시각 품질이나 독립성을 인증하지 않는다.

## 브라우저 실행 전 ui-plan, 실행 후 ui-report (선택)

기존 `inspect / plan / manifest`와 non-UI/legacy 결과는 그대로다. 새 명령은 명시적으로 호출할 때만 동작한다. Python 파일 API는 `run('ui-plan', path)` / `run('ui-report', path)`이며 추가 옵션은 없다. 동일한 읽기·parser·8 KiB 출력·generic 오류 경계를 재사용한다. 새 명령은 모든 문자열의 NUL도 거부한다. `no_declaration_gaps`는 선언 검사의 결과이며 실행·진위·파일 최신성·심미성·독립성 인증이 아니다. 앱 입력 가로채기나 Controller 완료 강제는 구현하지 않는다. 실제 브라우저 성능 개선 실증도 아니다.

브라우저 호출 **전** 현재 AI가 원래 동결된 의무를 `criteria`, `required_cases`에 옮기고 `ui-plan`을 실행한다. 누락을 수정하거나 unverified로 남긴다. 경로 이름으로 의미상 영향을 추론하지 않는다. `changed_paths`와 `shared_components`를 사람이/AI가 선언하고, 공통 테마·레이아웃이면 `scope:shared`, `expansion_reason`과 영향받는 화면·상태 case를 추가한다. 모든 필수 case·AC·변경·공유 component가 지원되는 계획에 매핑돼야 한다. 중복 ID/매핑은 오류, unknown/누락/미지원 자동화는 gap이다. 목록은 각각 최대 128개, 문자열은 1,024문자다. 예정 검사는 실제 수행 주장과 별개다.

다음은 작은 카드 간격 변경의 실행 가능한 가상 입력이다. JSON을 `ui-plan.json`으로 저장한다.

```json
{
  "version": 1, "id": "catalog-plan", "snapshot": "revision-b",
  "baseline": {"ref": "baseline.json#/normal", "snapshot": "design-a"},
  "owner": "implementer", "criteria": ["AC-01"],
  "changed_paths": ["src/card.css"], "shared_components": [],
  "required_cases": ["normal"], "scope": "local", "reason": "card spacing only",
  "whole_screen": "normal",
  "cases": [{
    "id": "normal", "criteria": ["AC-01"], "paths": ["src/card.css"], "components": [],
    "screen": "catalog", "action": "fresh", "reason": "changed spacing",
    "context": {
      "source": "revision-b", "baseline": "baseline.json#/normal", "baseline_snapshot": "design-a", "viewport": "800x600",
      "theme": "light", "content": "fixture-v1", "state": "normal",
      "environment": "browser-v1", "dependencies": "lock-v1"
    },
    "navigation": "open catalog using fixture-v1",
    "readiness": "catalog visible, fonts ready, loading absent",
    "timeout_ms": 5000, "automation": "supported"
  }]
}
```

```sh
python3 -B scripts/work_brief.py ui-plan ui-plan.json
```

정확한 스키마는 위 필드에 선택 `expansion_reason`만 추가 가능하다. case는 위 필드와 선택 `capture`만 받는다. `automation`은 `supported / manual / unavailable`, timeout은 정수 1..300000 ms다. `action`은 `fresh`(새 관측/캡처), `reuse`(유효 캡처 직접 이미지 검토), `functional`(상호작용 테스트), `unverified`다. 출력 `checks`의 case index/ID와 action/next를 사용한다. gap이면 보수적으로 `unverified / fresh_or_resolve`다. 전체 정상 화면 `whole_screen`은 visual case여야 하며 functional 테스트로 대체할 수 없다.

재사용은 case에 `capture:{"evidence":{"ref":"capture.json#/normal","snapshot":"revision-b"},"context":{...}}`를 추가하고 action을 `reuse`로 바꾼다. context는 위 아홉 비교 문자열의 명시 선언이며 baseline은 정확한 기준 ref다. 현재 source는 root snapshot, 기준 ref/snapshot은 root baseline.ref/snapshot과 같아야 한다. capture의 아홉 비교 입력이 모두 있어야 하고 현재 case와 정확히 같아야 한다. `environment`/`dependencies`에는 관련 버전·설정·의존성 선언을 구체적으로 넣고, 해당 없음도 명시한다. 하나라도 없거나 다르면 fresh 또는 unverified로 남긴다. 과거 snapshot·조건부 역사 자료는 현재 근거로 승격하지 않는다. ref는 기존 exact 파일#pointer 규칙이며 열거나 실행하지 않는다. 동일 선언 문자열은 authenticity/실제 freshness 증명이 아니다.

공유 테마 확대 예: 위 입력에서 `changed_paths:["src/theme.css"]`, `shared_components:["theme"]`, `scope:"shared"`, `expansion_reason:"shared colors affect catalog and checkout in light and dark"`로 선언한다. `required_cases`를 `catalog-light/catalog-dark/checkout-light/checkout-dark`로 늘리고 각 case의 ID·screen·theme·paths·components를 대응시킨다. 화면 이름과 component 연결은 현재 AI의 책임이다. 필수 case를 추가하고 실제 cases를 채우지 않으면 `missing_required_case`가 남는다. 기존 동결된 의무를 지우면서 범위를 줄이지 않는다.

현재 AI의 브라우저 절차:

1. 선택한 환경의 공식 도구 지원과 session 소유권을 확인한다. 지원하면 소유한 기존 session과 준비된 이동/fixture 단계를 재사용한다. 생성한 탭·데이터·서버의 cleanup 담당과 보관/종료 범위를 유지하며 타인 session을 소유한 것으로 간주하지 않는다.
2. 이동·기능 준비는 필요한 DOM/accessibility/state만 제한해서 확인한다. visible locator, 예상 state, 로딩 종료, font/image 준비처럼 결정적인 readiness 조건과 유한 timeout을 쓴다. 일괄 sleep/networkidle을 기본으로 쓰지 않는다. 원래 요구한 클릭·입력·초점·오류/재시도 검사는 유지한다.
3. 시각 판정에는 이미지를 직접 본다. 재사용 가능한 현재 캡처는 exact ref로 열람하고 과거 이미지 전체 복사·전체 재열람을 반복하지 않는다. 전체 정상 화면을 실제 크기로 보고 필요한 상세 확대를 추가한다. 수정 뒤 독립적인 **현재 전체 정상 화면 판단**은 새 캡처 여부와 별개로 필수다. pixel equality, geometry, 테스트 성공, 저장된 pass 문자열이나 다른 actor의 보고는 직접 시각 판단을 대신하지 않는다.
4. 미지원 자동화는 manual/unavailable로 명시한다. 임의 다른 브라우저로 조용히 전환하지 않는다. helper는 navigation/readiness 등 입력 문자열을 shell/browser 명령으로 평가하지 않는다. 실제 도구 호출·관측·정리는 현재 AI가 한다. [엄격 UI 계약](development-workflow.md#프론트엔드-선행-계약-plan-v3)과 독립 기능 검토는 그대로다.

실행 **후** `ui-report.json`은 정확히 `{plan,plan_hash,observations}`다. plan은 위 입력 전체, plan_hash는 ui-plan 출력의 SHA256(정렬 키·compact UTF-8 canonical JSON) 그대로다. 변경된 계획에는 새 hash가 필요하며 ID만으로 연결하지 않는다. observations는 최대 128개이고 case_id는 계획 내 고유 ID여야 한다. 예정 정보는 plan에, 실제 관측만 observations에 쓴다. 생략 case는 missing_observation이다. 예를 들어 아래 코드는 **가상의 보고 입력 작성법**이며 실제 실행 증거가 아니다.

```sh
python3 -B -c 'import json,sys; sys.path.insert(0,"scripts"); import work_brief as w; p=json.load(open("ui-plan.json")); r={"plan":p,"plan_hash":w.plan_hash(p),"observations":[]}; json.dump(r,open("ui-report.json","w"))'
python3 -B scripts/work_brief.py ui-report ui-report.json
```

관측 행 예시:

```json
{"case_id":"normal","status":"observed","capture_mode":"current",
 "evidence":{"ref":"capture.json#/normal","snapshot":"revision-b"},
 "metrics":{"preparation_ms":10,"navigation_ms":20,"wait_ms":0,"capture_ms":15,
            "review_ms":100,"retry_ms":0,"calls":3,"screenshots":1,
            "reused_captures":0,"output_bytes":256},
 "review":{"actor":"reviewer","independent":true,"after_corrections":true,
           "normal_screen":true,"judgment":"pass"}}
```

행 필수 키는 `case_id,status,metrics`, 선택 키는 `evidence,capture_mode,review,test_result`다. status는 observed/unverified, capture_mode는 current/reused/none이다. fresh는 current, reuse는 reused와 원래 exact evidence가 필요하다. functional은 현재 evidence와 test_result:pass/fail/unknown을 쓴다. review는 actor·independent·after_corrections·normal_screen·judgment(pass/fail/unknown)만 받는다. visual은 직접 review actor와 pass 판단이 있어야 지원되며 whole_screen은 실행 owner와 다른 actor의 독립·수정 후·정상 화면 판단까지 필요하다. 이 필드들은 실제 행위의 선언일 뿐 인증이 아니다. unverified 행에 pass/review를 동시에 선언하거나 독립 actor를 owner로 선언하면 오류다.

metrics는 preparation_ms/navigation_ms/wait_ms/test_ms/capture_ms/review_ms/retry_ms와 calls/screenshots/reused_captures/output_bytes만 받는다. 기간은 유한 숫자 0..86400000 ms, count는 정수 0..1000000000이다. bool·음수·비유한·과대값을 거부한다. 0은 실제 0이며 생략/null은 unknown으로 출력한다. reused/none인데 screenshots 양수, observed current인데 screenshots 0, observed reused인데 reused_captures 0 등 모순은 오류다. 겹칠 수 있는 phase를 합쳐 elapsed 시간을 만들지 않는다. 보고는 case별 관측·누락만 요약하며 observation 수는 model-call 수가 아니다. 공식 usage는 unavailable, model_calls는 unknown이다. 시간/byte를 token으로 변환하거나 절감량·전체 Mac 수집을 주장하지 않는다.

## manifest

```sh
python3 -B scripts/work_brief.py manifest artifacts/preservation.json
python3 -B scripts/work_brief.py manifest artifacts/report.json --pointer /preservation --prior artifacts/prior.json --prior-pointer /preservation
```

선택한 값은 `{ "path": "evidence/screen.png", "sha256": "<64 hex characters>" }` 행의 목록이다. 최대 20,000행이며 중복 path·잘못된 행/해시·추가 필드는 거부한다. root 목록은 행당 5 token과 목록 자체 1 token이므로 20,000행은 100,001 token이다. wrapper와 선택되지 않은 다른 필드도 파일 전체의 150,000 token·4 MiB·깊이 32 한도에 함께 포함된다. 이 한도들은 모두 만족해야 하며 긴 path나 큰 wrapper가 있으면 행 수가 20,000 미만이어도 거부한다. prior 파일도 별도로 같은 한도를 적용한다. 한도를 풀거나 입력 일부만 잘라 요약하는 옵션은 없다. 이 artifact 한도는 provider 원본 세션 한도를 변경하지 않는다.

path는 문자열로만 취급하고 실제 경로 정규화·파일 접근을 하지 않는다. 다른 표기의 동일 파일 여부는 알 수 없다. digest 선언 비교는 대소문자를 구분하지 않는다.

총 행 수와 고정 범주별 수를 출력한다. 경로 segment가 `reports/evidence/artifacts/captures/screenshots`이면 `generated_evidence`가 우선이다. JSON metadata는 다음 이름 형태도 같은 범주로 분류한다: `receipt`/`receipts` 디렉터리(영문·숫자 label을 `-`/`_`로 붙인 `guard-receipts`, `receipts-v2`, `stop_receipts` 등 포함), `inspection`/`inspections` 아래 `snapshot.json` 또는 `snapshot-…json`/`snapshot_…json`, 바로 위 디렉터리가 `backend`/`review` 또는 같은 label 방식의 변형인 `report.json`. 이름 비교는 대소문자를 구분하지 않고 `\\`도 구분자로 취급한다. 예를 들어 `receipts/run.json`, `inspection/snapshot.json`, `backend/report.json`, `review/report.json`을 포함한다. 일반 `settings.json`, `backend/config.json`, `product/report.json` 등 모든 JSON을 생성 증거로 보지는 않는다.

나머지는 확장자에 따라 `images/databases/source/documents/other`다. 이름 기반 heuristic이며 실제 생성 출처를 증명하지 않는다. 예전 목록을 명시하면 전체/범주 증감, 추가·제거 path 수와 바뀐 digest 선언 수를 비교한다. 모든 행은 계속 집계하며 전체 경로는 출력하지 않는다.

생성 증거가 50% 이상(1개 이상)이거나 이전보다 늘면 보존 의무를 검토하라는 advisory를 낸다. 누적·재귀 목록 증가 가능성을 검토할 신호일 뿐 기존 의무를 삭제하거나 새 필터를 자동 적용하지 않는다. 해시 목록은 파일의 현재 내용·참조 유효성·immutability·쓰기 방지를 증명하지 않는다.

## 검증과 비용 경계

일반 단위 테스트·타입 검사·빌드·파일 대조는 모델을 호출하지 않는 한 실행 자체로 모델 토큰을 쓰지 않는다. AI가 검사 계획·테스트 코드를 만들고 코드·로그·이미지를 읽어 판단하거나 보고할 때는 토큰을 사용한다. 모델을 호출하는 테스트는 별도다. 실행 시간·테스트 개수·콘솔 바이트를 토큰 사용량으로 환산하지 않는다. [Codex 사용량 설명](https://learn.chatgpt.com/docs/pricing)은 파일·대화·도구 결과도 모델 입력에 포함됨을 설명한다.

| 담당 | 새로 맡을 판단 | 기본 재사용 |
| --- | --- | --- |
| 작성자 | 변경 영향에 맞는 자체 검사와 실패 수정 | 유효한 무변경 영역의 결과 |
| 독립 검증자 | 원래 요구 해석, 테스트의 적절성, 누락된 경계·연동 | 대상 소스·관련 의존성/환경·명령·종료 상태가 확인된 자체 검사 결과 |
| 독립 디자이너 | 현재 전체 정상 화면과 필수 시각 기준에 대한 직접 판단 | 현재 구현·동일 비교 조건에 연결된 유효 캡처; pass 문구는 대체 근거가 아님 |
| 조율자 | 원래 AC, 필수 누락·실패, 역할 간 충돌과 근거 연결 | 위 담당자의 확인 가능한 결과와 정확한 참조 |

인계는 성공/실패/미검증 요약과 필요한 증거 참조부터 전달한다. 실패 로그는 관련 구간을 먼저 읽고 원본 전체는 보존한다. 대형 JSON·과거 증거 목록·모든 캡처를 각 역할의 입력에 다시 복사하지 않는다. 요약은 근거를 대신하지 않으며 충돌·누락·불확실성이나 원래 필수 검사가 있으면 해당 원문과 실행으로 넓힌다. 재사용 검사의 새 담당자·실행 시각을 꾸미지 않는다.

### 검증과 증거 수집의 반복 줄이기

실행 전 기존 작업 지시나 선택한 `ui-plan`에 원래 AC·미해결 지적과 변경된 경로·상태를
대응시키고, 새 실행·직접 판단·유효 근거 재사용을 구분한다. 수정 영향과 경계가 같은 경우에만
대표 사례를 공유하며 화면 폭·상태·역할·시점의 모든 조합을 관행적으로 곱하지 않는다.
권한·동시성·복구 등 동작이 다른 경계, 새 실패와 필수 사례는 각각 남긴다. 수정 후 현재 전체
정상 화면의 독립 판단과 원래 필수 기능 검토는 그대로 수행하며 숫자 상한으로 줄이지 않는다.

대량 촬영이나 같은 형식의 증거를 만들기 전, 처음 필요한 실제 자료 한 건을 기존 검사기로
확인해 command·종료값·원본·참조·필수 필드의 연결을 점검한다. 유효한 기록 방식을 이어 쓰고
형식 오류가 있으면 그 경로부터 고친다. 별도 시험 산출물이나 모델 호출을 만들지 않는다.
형식 검사는 이미지 직접 판단과 기능 검증을 대신하지 않으며 원문 영수증은 수정하지 않는다.

재검토 인계에는 바뀐 파일·지적·무효화된 근거와 계속 유효한 정확한 참조를 먼저 준다.
근거 목록·DOM·보고서를 역할마다 복제하거나 모든 성공 로그를 다시 출력하지 않는다.
수신자는 자신의 독립 판단에 필요한 원래 요구와 실제 자료를 직접 확인하고, 변경·모순·누락이
확인된 범위만 넓힌다. 계획표와 결과 요약은 기존 기록에 통합하며 별도 보고 gate를 추가하지 않는다.

재실행은 소스/관련 환경 변경, 실패, 근거 부재·불일치, 새 위험, 명시된 재현 의무로 정당화한다. 확률적 동작·동시성·권한·데이터 이전처럼 반복 실행이 검증 목적 자체인 경우는 횟수와 이유를 먼저 정한다. 전체 회귀를 재사용해도 필요한 독립 판단과 새 경계 검사는 남긴다. 과거 보존 의무와 현재 검증 범위는 별개이며 현재 실행 중인 필수 의무는 이 규칙으로 줄이지 않는다.

실패한 검사 원문을 보존하고 변경되거나 실패한 관련 검사만 재실행한다. 새로 수행한 distinct 검사와 상속한 근거·반복 실행 횟수를 구분한다. 기존 독립 기능 검토·전체 화면 품질 검토, 작성자/실행자/판정자 attribution과 개인정보 기준을 유지한다. 활성 계약과 현재 동결된 검증 의무를 이 요약으로 대체하지 않는다.

```sh
python3 -B -m unittest discover -s tests -p 'test_work_brief.py' -v
python3 -B scripts/workflow.py check --project .
git diff --check
```

`execution_records`의 관측 event/item 수는 model-call 수가 아니다. 이 도구는 native usage source가 없을 때 `unavailable` 경계를 유지하며 토큰·모델 호출 수·절감량을 추정하거나 provider 로그를 해석하지 않는다. 요청한 native 기본값은 실제 모델/effort 관측이 아니며 미확인은 그대로 남긴다.
