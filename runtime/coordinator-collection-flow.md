# 명시 조율자 수집 흐름

`scripts/coordinator_collection_flow.py`는 하나의 닫힌 Orca/Codex 조율자 native 턴을 선택하고, 바인딩·manifest·측정 범위를 검토한 뒤 기존 [명시 원본 수집기](request-usage-collection.md)에 연결한다. 자동 업무 추론이나 현재 열린 턴 수집은 지원하지 않는다. [바인딩 초안](coordinator-usage.md#명시적으로-선택한-조율자-턴의-바인딩-초안)의 기존 파서와 DB 검사를 재사용하며 기존 공개 API는 변경하지 않는다.

## 입력과 준비

별도 flow recipe version 1은 아래 필드를 **모두 정확히** 받는다. draft recipe version 1과 다른 형식이며 `hook_config`, `task_title`, `collection_id`, `collection_directory`가 추가된다. ID와 경로는 가상 예시다.

```json
{
  "schema_version": 1,
  "project": "/path/to/project",
  "trace_db": "/private/example/inputs/trace.sqlite3",
  "hook_config": "/private/example/inputs/hook.json",
  "request_id": "request_example",
  "actor_id": "coordinator_example",
  "task_id": "logical_task_example",
  "task_title": "선택한 결과 취합",
  "session_file": "/private/example/sources/session.jsonl",
  "session_id": "session_example",
  "native_turn_id": "turn_example",
  "scope": "single_work",
  "collection_id": "collection_example",
  "collection_directory": "/private/example/collected"
}
```

호출자는 턴 안의 **모든** 사용자 메시지가 같은 논리 작업이라고 `single_work`를 선언한다. 혼합 업무는 입력하지 않는다. 원문 의미를 분석해 거짓 선언을 판별하는 기능은 없다. task_id는 명시한 논리 작업 ID이며 native Task ID라는 주장이 아니다. project/DB/hook/source는 기존 canonical 절대 경로여야 하며 DB에는 해당 요청의 최상위 coordinator actor가 이미 있어야 한다. hook config의 project와 trace_db는 recipe와 같아야 한다. 현재 열린 턴, 잘못된 routing·ID, 누락·중첩·모호한 턴, 미측정·한도 초과 원본은 거부한다. 기존 파서의 크기 한도를 올리지 않는다.

recipe·DB·hook config와 준비 산출물은 프로젝트/Git 밖의 소유자 전용 비공개 경로를 사용한다. 준비 디렉터리와 수집 디렉터리는 서로 겹치지 않고 모든 입력 파일의 부모 밖에 있어야 한다. 기존 파일은 덮어쓰지 않는다. 준비 파일의 동일 바이트 재실행은 inode/mtime을 보존하며 다른 입력·출력 충돌은 거부한다. 실패 시 일부 준비 파일이 남을 수 있으므로 수정한 입력은 새로운 비공개 준비 경로에 검토한다.

```sh
python3 scripts/coordinator_collection_flow.py prepare \
  --input /private/example/inputs/flow.json \
  --directory /private/example/prepared
```

준비는 `draft_coordinator_binding.build`를 호출하여 `draft-recipe.json`, `binding.json`, `manifest.json`, `review.json`을 생성한다. `prepare.lock`은 동시 준비를 막는 비공개 잠금 파일이다. 원문·도구 결과·추론은 저장하지 않는다. 준비는 DB 쓰기, native 호출, hook 실행을 하지 않는다. 반환값은 `requires_review:true`, `execution_authorized:false`이며 자동 승인하지 않는다.

## 검토와 명시 수입

review.json에서 요청·actor·프로젝트·DB·native coordinator config·세션/파일/닫힌 턴·논리 작업·제목·바인딩의 모든 메시지 행/해시·manifest·선택 측정값·제외 범위를 검토한다. JSON과 경로·해시·검토 내용 자체도 비공개다. CLI의 `approve_sha256`는 **review.json 전체 JSON 값**을 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')`로 직렬화한 SHA256이다. digest 자체는 review 내부에 넣지 않는다. 키 순서/공백은 정규 해시에 포함되지 않지만 기존 준비 파일의 바이트 변경은 replay 검사에서 거부한다. recipe·config·binding·manifest는 별도로 바이트 해시를 고정하고 선택 source의 파서 해시와 측정값도 고정한다.

검토자가 확인한 정확한 해시를 명시한다. 해시를 자동 조회·복사해 승인하는 스크립트로 검토를 대신하지 않는다.

```sh
python3 scripts/coordinator_collection_flow.py import \
  --input /private/example/inputs/flow.json \
  --directory /private/example/prepared \
  --approve-sha256 REVIEWED_64_HEX_SHA256 \
  --orca-cli /path/to/orca
```

version 1 수입은 현재 recipe/config/DB root/source로 준비를 다시 검증한 뒤 기존 `collect_request_usage.collect`를 호출한다. 다른 요청·actor·source·config·binding·측정 또는 제목으로 재연결하지 않는다. version 1은 준비 이후 source append도 해시가 달라지므로 새 준비·검토가 필요하다. 동일 입력의 수입 replay는 기존 journal과 물리 session/turn 중복 검사로 중복 이벤트를 만들지 않는다. 현재 `ORCA_AGENT_SESSION_ID`와 hook config의 native coordinator가 같아야 한다. worker는 이 진입점에서 선택하지 않으므로 native worker 호출도 없다. 수집기의 fresh source 검증, 읽기 전용 DB staging, 물리 구간 충돌 및 원자적 DB 수입을 유지한다.

승인 해시는 검토한 내용의 일치 확인이며 검토자의 신원 증명이나 OS/Orca 실행 권한 부여가 아니다. 같은 사용자에 의한 파일시스템 변경을 잠그는 기능은 없으며 외부 동시 변경을 완전히 방지한다고 주장하지 않는다. 실제 이전 기록·사용자 DB로 이 명령을 시험하지 않는다.

성공은 exit 0, 준비 부적격/미측정은 exit 1, 잘못된 입력·승인·IO·충돌·수입 실패는 exit 2의 제한된 JSON 오류다. 원본 오류 원문은 출력하지 않는다.

## 수집 범위와 검증

coverage는 `selected_coordinator_turn_only`, `stop_delivery_inferred:false`, `full_usage_complete:false`다. 현재 열린 턴, 선택하지 않은 턴, worker 사용량과 도구별 토큰은 미측정으로 표시한다. Stop 전달, native finish, 요청 마감과 업무 의미 분류는 제외한다. 성공은 전체 요청의 완전 수집이나 Stop 수신을 뜻하지 않으며 부모가 별도로 Stop/exit/사용량 수입을 마감해야 한다.

```sh
python3 -m unittest discover -s tests -p test_coordinator_collection_flow.py -v
PYTHONPATH=scripts:tests python3 -m unittest test_native_record test_native_turn_record test_draft_coordinator_binding test_coordinator_collection_flow test_collect_request_usage -v
```

기본 TemporaryDirectory 합성 원본과 SQLite로 CLI 준비·수입·replay, 변경 승인 거부, 열린/모호한 턴, 잘못된 ID·중복 키·한도·경로·출력 충돌, DB 불변·원자성·물리 중복과 원문 비저장을 검사한다. 실제 환경의 전체 사용량·권한·사람 검토를 이 합성 검사로 증명하지 않는다.

## version 2: 큰 원본의 닫힌 턴 선택

위 가상 recipe의 `schema_version`을 `2`로 바꾸고 다음 필드 하나를 추가한다. 나머지 필드는 모두 동일하다. CLI 명령과 명시 검토 절차도 같다. 구형 recipe를 자동으로 전환하지 않는다.

```json
"source_selection": {"kind": "closed_coordinator_turn", "scan_max_bytes": 1073741824}
```

`scan_max_bytes`는 bool이 아닌 정수이며 134217729–1073741824이다. 원본 하나, 세션 하나, 명시한 닫힌 coordinator 턴 하나만 처리한다. 호출자는 선택한 턴의 모든 사용자 메시지가 진짜 하나의 작업임을 확인해야 한다. 기존 요청의 등록된 최상위 coordinator actor가 필요하고, 준비·수입·replay 모두 현재 native coordinator/config와 actor의 role/parent/body를 확인한다. 설정·전역 hook·제외 세션 목록이나 프로필을 변경하지 않는다.

| 경계 | v2 한도 |
| --- | --- |
| 원본 전체 | 호출자 scan ceiling 이하, 최대 1GiB; 호출당 전체 스캔 한 번 |
| 물리 행 / 행 바이트 / JSON 깊이 | 2000000 / 8388608 / 64 |
| 선택 시작 행 첫 바이트부터 종료 행 LF까지 | 67108864 bytes |
| 선택 사용자 메시지 / counter / context / 메타데이터 행 | 1000 / 8192 / 8192 / 총 16384 |
| 보존 메타데이터의 canonical UTF8 직렬화 | 8388608 bytes 이하, 원래 선행·후행 검증 witness 포함 |
| 최종 수입 증거의 canonical UTF8 직렬화 | 8388608 bytes 이하, 게시·DB staging 전에 검사 |

원본 전체를 byte 0부터 EOF까지 파싱한다. 빈 행도 원본 해시에 포함하며 EOF까지 모든 행이 LF로 끝나야 한다. 기본 native/worker reader의 128MiB·행·깊이 제한은 그대로다. 선택 시작/종료의 원래 절대 행 번호(1-based), 바이트 좌표(0-based half-open), 원래 counter/context/message/routing을 보존한다. 첫 두 시작 행, 마지막 선행 시작/종료·counter(잘못된 값/null도 그대로)·context와 필요한 후행 witness만 남긴다. 이전 counter가 없거나 모호하면 기존 첫 턴 규칙 이상으로 추정하지 않는다. 원문·도구 결과는 일시적으로만 읽으며 JSONL 사본이나 필터링된 원본을 만들지 않는다.

닫히지 않은 선택 턴, abort, 중첩, 잘못된 routing, worker 배정, selected-ID 중복 시작/종료, 다음 턴 시작 전의 범위 밖 사용량, 불명확한 baseline/inherited counter, 잘못된 마지막 increment는 거부한다. 뒤의 무관한 열린 턴은 허용하지만 측정하지 않는다. 한도 초과로 일부만 측정하거나 사용자 메시지를 의미별로 나누지 않는다.

원본과 부모는 모두 현재 사용자 소유, canonical/no-symlink, 원본은 regular/single-link이며 group/other **쓰기** 비트(mask022)가 없어야 한다. 읽기 전용 원본0644·부모0755는 허용한다. recipe/config/DB/output은 기존 owner-only(mask077) 경계를 유지한다. 실제 원본이나 부모에 chmod/권한 수리·복사를 하지 않는다. 권한 통과가 턴의 수집 적격성을 뜻하지는 않는다.

준비는 추가로 `initial-observation.json`을 독점0600으로 고정한다. 이 파일은 최초 전체 원본 SHA256/bytes/lines/fingerprint이며, `review.json`에는 그 참조 해시와 선택 종료까지의 원래 prefix 해시·좌표, 선택 raw interval 해시·좌표, 정확한 선택 메타데이터·프로필·사용량·binding 및 root actor를 고정한다. 검토 해시는 계속 사람이 확인해 명시해야 한다. 자동 조회/복사는 승인이 아니다. 재준비도 기존 파일을 교체하지 않는다.

수입/replay는 준비를 다시 실행하지 않고 `collect_request_usage.collect(manifest_file, directory, cli, approved_review_sha256=EXPLICIT_REVIEWED_HASH)`에 연결한다. manifest v2는 기존 필드 그대로, coordinator item 한 개에만 `source_selection`과 `review_file`을 추가하며 worker는 빈 배열이어야 한다. 직접 v2 collect에도 승인 해시가 필수다. draft v2는 기존 draft 필드에 같은 selector 하나를 추가한다. `_SelectedSource.read_coordinator_turn(..., scan_max_bytes, anchors=...)` 결과를 binding/inspect/수집 내부 단계가 공유하므로 호출당 소스 패스는 하나다.

매 호출은 동일 path/dev/ino/uid·선택 prefix·정확한 선택 semantics와 최초 전체 원본 anchor를 확인한다. 최초 수입 후에는 그 수입 시점의 전체 원본 anchor도 함께 확인한다. 두 anchor의 길이보다 작아지거나 anchor 안의 바이트가 바뀌면 거부한다. 그 뒤의 완전 검증된 무관한 suffix 추가만 허용한다. 아직 관측하지 않았던 suffix의 과거 내용까지 증명하지는 않는다. 호출 안에서 source size/mtime/ctime/inode가 바뀌면 append라도 거부하며, staging 직전·live COMMIT 때 입력 바이트와 현재 소유 관계를 다시 확인한다. 동일 사용자에 의한 악의적 변경 후 원상복구나 최종 검사 후 변경을 막는 파일시스템 트랜잭션은 아니다.

수입 증거의 `source.sha256/bytes/lines/identity`는 최초 성공 수입의 **전체** 원본 관측이다. `source_selection.prefix/interval`은 별도의 **raw** 해시·좌표다. 전체 선택 메타데이터는 변경 불가 review에 보존하고, 수입 증거에는 중복 저장 대신 `selected_metadata_sha256`, `review_reference`, `initial_observation_reference`와 검토·초기 관측 digest를 저장한다. 메타데이터 해시는 위와 동일한 canonical 알고리즘으로 오늘의 정확한 메타데이터와 검토된 정확한 메타데이터 양쪽을 계산·비교한다. 참조 누락·변경도 거부하며, digest만 믿고 참조 검증을 생략하지 않는다. v2 증거만 compact canonical JSON을 사용한다. turn/session/binding/recovery_contexts는 그대로 보존한다. 이는 5000 context에서 중복 증거가 기존 importer 8MiB를 넘는 재현 뒤 승인된 비중복 표현이며, 동결된 설계 문서나 이전 독립 설계 검토를 소급 변경하지 않는다.

replay는 최초 증거·DB origin·입력 해시·기존 행을 덮어쓰지 않는다. 응답의 `current_source_observation`은 이번 관측, `historical_record_reference`는 최초 증거 참조이며 `imported_source_observation_is_historical:true`로 구분한다. 현재 관측을 별도 이력으로 저장하지 않는다. 한 번 실패하면 일부 비공개 준비/증거/journal이 남을 수 있지만 DB는 staging/rollback 경계를 유지한다.

새 모드의 고정 사유는 `selected_source_limit`, `selected_source_changed`, `selected_review_changed`, `selected_owner_changed`, `selected_source_invalid`, `selected_source_unavailable`과 기존 고정 검증 사유다. CLI는 비공개 입력·예외 원문을 출력하지 않는다. 준비의 부적격/미측정은 exit1, 잘못된 입력/승인/IO/충돌은 exit2다. synthetic >128MiB 선택·v1 기본 거부, append/replay, 5000 context 압축 수입과 변조/rollback 검사를 사용한다. 최종 독립 코드 검토, 실제 순수 closed root 턴 선택·DB 사본 수입/replay/기존 행·Stop/exit/사용량·원래 정책 복원은 부모의 별도 마감이다. 전체 사용량, 성능·토큰 절감은 미확인이다.

선택한 턴이 닫혔어도 같은 세션의 다른 턴이 원본을 갱신하면 읽기 중 안정성 검사에서
`selected_source_changed`로 거부한다. 이는 JSON 형식 오류(`selected_source_invalid`)와 구분한다.
원본이 안정된 뒤 같은 명시 입력을 다시 확인하며, 복사·권한 변경·일부 구간만 읽기로 우회하지 않는다.
긴 스캔을 yield한 뒤 같은 세션의 상태 조회·다른 도구 결과를 반복 추가하면 원본이 다시 바뀔 수
있다. 스캔은 도구의 유한 대기 범위에서 완료를 기다린 뒤 다음 조회로 이어간다. 같은 원본을
쓰는 작업과의 병렬화는 피하고, 서로 다른 독립 파일의 조사·검사는 기존대로 묶을 수 있다.

## Explicit response-record accounting

For schema2 closed coordinator-turn recipes only, add
`"accounting_source": "token_usage_record"` to `source_selection`. The absent
option retains token_count accounting, including refusal of contradictory compaction
notifications. This is an explicit choice of separate evidence, not a repair of those
notifications. Other values and worker/followup usage are unsupported.

The selected family reads top-level `token_usage_record` events only. It validates
session/thread, root/turn and unique response IDs, all six counters (including cache
write), and reconciles every response with both turn and thread cumulative values.
An optional `model` label is retained exactly when present. It must be a nonempty
ASCII model label of at most 200 characters, starting with an alphanumeric character
and otherwise using `A-Za-z0-9_./:+-`;
null, malformed labels and all other extra fields are refused. Legacy records without
the field remain unchanged; the label alone does not authorize pricing or prove a launch profile.
The complete scanned series must start at a reconciled zero; it never derives an
unknown initial counter by subtraction. Selected later turns retain the preceding
record and native boundary witnesses. Missing counters, identity mismatches, duplicates,
out-of-window usage, unsafe integers and inconsistent chronology fail closed.

Measured version3 usage declares `codex.token_usage_record.cumulative_delta.v1` and
retains typed response witnesses for trace validation. The recipe, immutable review,
source metadata and replay bind the choice. Existing limits, physical ownership checks,
full-source anchors and staged atomic import remain applicable. Saved evidence and old
DB rows are preserved; conflicts with earlier accounting require explicit resolution.
Coverage remains partial selected coordinator-turn coverage. Native worker/Stop
collection and other applications are outside this mode.
