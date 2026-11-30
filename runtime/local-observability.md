# 명시한 로컬 요청을 배치 수집하기

`scripts/local_observability.py`는 **이미 존재하는 trace DB의 정확한 요청 목록**을
별도 feedback DB에 모으는 수동 배치 도구다. [최소 요약 교환](feedback-exchange.md)의
`read_key`, `make_bundle`, `validate_bundle`, `merge`를 재사용하며 교환 v1과 DB 버전 101은 바꾸지 않는다.
원본 DB·기존 교환 파일·증거는 수정하지 않는다. 파일 검색, 세션 발견, 앱 RPC, 모델 호출,
네트워크, daemon, hook 설치, 전역 설정 변경, 자동 등록은 없다.

검증 범위: 수집기 25개 검사와 별도 검증자의 6개 경계 검사 묶음·CLI 29회가 통과했다.
기존 교환 검사 17개는 동일 소스의 결과를 재사용했다. 실제 종료된 요청 1건의 미측정 기록으로
preview → 수입 → 중복 재수입, 원본 보존을 확인했다. 실제 토큰 측정값 수입과 앱별 자동 연결은
이 검증에 포함되지 않으며, 미측정은 0으로 바꾸지 않는다.

## 비공개 준비와 registry

저장소 밖의 기존 소유자 전용 디렉터리(0700)에 registry·기존 32바이트 교환 키·별도 출력 DB를 둔다.
파일은 0600이어야 한다. 키가 아직 없다면 먼저 [교환 키 준비](feedback-exchange.md#처음-한-번-준비)를
명시적으로 수행한다. 수집 명령 자체는 키나 디렉터리를 만들거나 기존 권한을 바꾸지 않는다.
키·registry·요약은 공개 자료가 아니며 Git에 넣지 않는다.

다음은 가상 경로·ID·커밋을 쓴 `registry.json` 전체 예다. 실제 기존 요청과 경로를 직접 지정한다.
필드는 모두 필수이며 알 수 없는 필드, 중복 JSON 키, 중복 선택은 거부한다.

```json
{
  "version": 1,
  "enabled": true,
  "key_path": "/private/example-feedback/exchange.key",
  "output_db": "/private/example-feedback/local-feedback.sqlite3",
  "entries": [
    {
      "source_db": "/private/example-feedback/project-trace.sqlite3",
      "project_id": "example-project",
      "request_id": "request-example",
      "workflow_commit": "0123456789abcdef0123456789abcdef01234567",
      "app": "orca",
      "verification": "unknown",
      "rework": "unknown"
    }
  ]
}
```

- 경로는 절대 로컬 경로다. 환경 변수·`~` 확장, 상대 경로, `..`, glob, URI는 지원하지 않는다.
- `project_id`는 안정적인 프로젝트 별칭이고 `request_id`는 기존 요청 ID다. 각각 1–200자의
  영숫자 및 `_.:-`를 사용하며 첫 글자는 영숫자다. 프로젝트별 요청 ID를 재사용하지 않는다.
- `app`: `orca/paseo/codex/other/unknown`, `verification`: `passed/failed/unknown`,
  `rework`: `none/requirements/implementation/verification/environment/unknown`.
  앱·커밋·검증·재작업은 **입력자의 선언**이다. 자동 관측, 실제 앱 어댑터 실행, 독립 검증 통과를 뜻하지 않는다.
- `enabled:false`도 완전하고 유효한 registry여야 한다. 문법·형식 검사 후 즉시 `disabled`를 반환하며
  명시된 source/key/output 경로를 stat·open하지 않는다. registry 자체의 비공개 파일 검사는 수행한다.

출처는 현재 `trace_store.Store`의 기존 v1 스키마다. 이 작은 첫 버전은 **WAL 모드가 아니고
`-wal/-shm/-journal`이 없는 DB**만 받는다. WAL DB를 닫거나 체크포인트하는 것만으로는 영구 journal mode가
rollback 모드로 바뀌지 않는다. 이미 지원되는 rollback 모드 원본이나 별도로 승인된 준비 절차가 필요하다.
수집기는 원본을 체크포인트·journal mode 변환·chmod하거나 sidecar를 지우지 않는다. 임의 앱 DB, 변경된 스키마,
view·trigger·추가 index, symlink, hardlink, 파일이 아닌 입력은 거부한다.
기존 feedback 출력도 동일한 제한과 별도 101 스키마 검사를 받는다. 빈 임의 SQLite 파일은 지원하지 않는다.
새 출력은 처음 성공한 수입 때 0600으로 생성한다. 출력 parent는 미리 준비한다.

선택 행의 전체 `kind`·`id`는 text 타입, 저장된 바이트 길이, NUL 부재를 먼저 검사한다.
잘린 접두사를 원래 값으로 인정하지 않으며, 지원하는 정확한 kind와 JSON body의 원래 ID 일치를 확인한다.

## Preview, 수집, 재실행

```sh
python3 scripts/local_observability.py preview \
  --registry /private/example-feedback/registry.json
python3 scripts/local_observability.py collect \
  --registry /private/example-feedback/registry.json
# 같은 명령을 다시 실행하면 성공했던 동일 항목은 duplicate다.
python3 scripts/local_observability.py collect \
  --registry /private/example-feedback/registry.json
```

`preview`는 원본과 기존 목적지를 읽기 전용으로 검사하고, 목록 순서대로 수입했을 때의
`ready/duplicate/failed/unavailable`을 반환한다. DB나 결과 파일을 쓰지 않으며 출력 coverage는
`projected_destination`이다. preview는 예약·잠금·수집 승인이 아니므로 collect에서 다시 검사한다.
`collect`는 같은 projection을 기존 merge로 반영한다. 한 항목 실패가 앞선 성공을 취소하지 않으며,
뒤의 독립 항목도 검사한다. 각 원본 DB당 하나의 읽기 transaction에서 선택 자료를 만들고,
모든 원본 선택을 검사한 다음 출력 수입을 시작한다. 여러 원본 전체의 원자적 스냅샷은 아니다.

성공 결과 예:

```json
{
  "status": "ok",
  "counts": {"selected": 1, "ready": 0, "imported": 1, "duplicate": 0, "failed": 0, "unavailable": 0},
  "entries": [{"index": 0, "status": "imported"}],
  "coverage_scope": "destination",
  "coverage": {
    "requests": 1, "actors": 2, "actors_with_measurements": 1,
    "actors_without_measurements": 1, "observations": 1, "measured_total_tokens": 120,
    "full_usage_complete": false, "evidence": "local-validation-summary-only"
  }
}
```

출력에는 0부터 시작하는 registry index와 고정 상태·오류 코드·개수·기존 허용 집계만 담는다.
원래 ID·경로·키·SQL·예외 원문·bundle은 stdout/stderr로 내보내지 않는다.
`unavailable`은 없는 DB/요청, `failed`는 잘못된 자료·한도·충돌 등이다.
측정이 없는 정상 요청은 수입될 수 있으며 `actors_without_measurements`에 나타난다.
`status:partial` 또는 `invalid`는 종료 2, `ok/disabled`는 종료 0이다.
전역 registry/key/destination 검사 실패는 항목 수입 전 `invalid`로 끝난다.
`disabled`의 coverage는 읽지 않았으므로 null이다.

Python 호출은 `run(registry_path, "preview" | "collect")`이며 같은 제한된 dict를 반환한다.
API 호출자는 예상된 입력·파일·SQLite 예외를 처리한다. CLI `main`은 이 예외를 고정 오류로 최소화한다.

## 충돌과 재시작

같은 프로젝트·요청의 동일 최소 요약은 중복이다. 동일 요청의 요약·선언이 바뀌면
`request_conflict`로 거부하고 이전 결과를 보존한다. 제외된 원문 내용만 바뀐 경우는 요약 변화로 추적하지 않는다.
서로 다른 프로젝트라도 같은 측정 키 또는 같은 세션의 겹치거나 경계를 공유하는 구간은
`measurement_conflict`다. 다른 교환 키는 `key_conflict`다.

충돌 시 원본과 기존 목적지를 보존하고 private registry index로 원인을 확인한다.
요청 ID·프로젝트 별칭·앱·키를 바꿔 충돌을 새 측정으로 우회하지 않는다.
잘못 선택한 미수입 항목을 바로잡은 뒤 같은 명령을 실행한다. 앞서 성공한 항목은 duplicate가 되어 재합산되지 않는다.
이미 수입한 결과의 정정·삭제·이력 병합은 이 도구의 기능이 아니며 별도 검토가 필요하다.
출처·목적지·registry·키의 동일 경로/inode 및 DB sidecar 이름 충돌도 수입 전에 거부한다.

목적지에는 이 배치 하나만 접근하도록 운영하고 외부 교환 수입·편집과 동시에 실행하지 않는다.
각 수입 직전에 목적지를 다시 제한 검사하고 기존 merge의 transaction이 최종 중복·충돌을 재검사한다.
파일 메타데이터 검사는 불변 내용의 증명이 아니다. 악의적인 동시 파일 교체나 외부 writer에 대한
OS 격리·인증을 제공하지 않으며 그런 실행 환경은 지원하지 않는다.

## 제한과 실제 측정 범위

| 경계 | 고정 상한 |
| --- | --- |
| Registry | 64 KiB, 32개 선택, JSON 깊이 16·항목 4096 |
| 원본 DB | 파일 64 MiB, 기존 요청 index 필요 |
| 요청별 선택 행 | 2048행, 행당 64 KiB, 합계 2 MiB; 배우/usage 각각 128개 |
| 배치 선택 자료 | 합계 8 MiB; 단계 사이 30초 경과 시 나머지 거부 |
| JSON | decode 전 크기 제한; projection 전 JSON 중복 키·깊이·항목 검사 |
| 읽기 SQLite | 스냅샷당 2초 또는 VM 200만 단계, busy timeout 0.2초 |
| 기존/예상 목적지 | 256 요청, 1024 배우, 1024 측정, 행당 64 KiB, body 합계 4 MiB |
| 출력 파일 | 8 MiB보다 작은 보수적 여유 공간 검사, 항목당 512 KiB 여유 필요 |

기존 merge는 bounded preflight 뒤 그대로 호출한다. SQLite 기본 busy timeout 5초를 사용하며,
읽기 단계의 VM callback은 merge에 설치되지 않는다. 행·byte·관측 수와 엄격한 스키마 제한으로 merge 입력을
제한한다. 30초는 단계 진입 검사이며 전체 명령의 강제 종료 시한이나 실시간 실행 보장은 아니다.
한도에 닿으면 자동 분할·확장·삭제하지 않는다. 원본·키·registry·feedback과 테스트 보고서의
보관 기간, 백업, 삭제, 제한에 맞는 아카이브는 사용자가 관리한다. 변경 요청을 다른 DB에
분리하더라도 전체 중복 제거가 자동 보장되는 것은 아니다.

요청/actor의 필요한 metadata와 usage만 projection에 사용한다. 선택 요청의 일반 이벤트는
kind만 확인하고 메시지·코드·도구 detail과 collections 증거는 가져오지 않는다.
지원된 usage의 기존 검증에 필요한 detail만 읽고 원본 transcript를 열거나 해시를 다시 계산하지 않는다.
원래 식별자·모델명은 기존 HMAC 가명으로만 저장하고 요청 제목·개인 경로·정확 시각·원문 증거는 제외한다.
허용된 역할과 관측 effort만 유지하며 requested/default를 actual로 바꾸지 않는다.
알 수 없는 모델·effort는 null, 측정이 전혀 없는 토큰 합계는 null이다.
legacy actor usage나 모르는 usage source는 유효 측정이 되지 않는다. 잘못된 usage가 있으면 그 요청을 거부한다.

현재 측정은 기존 `codex.token_count.cumulative_delta.v1` 이벤트에 한정된다.
`full_usage_complete`는 항상 false다. 실제 모델명별 grouping, 시간·도구 횟수·도구별 토큰·비용 필드는
새로 추가하지 않는다. 검증 결과는 선언이며 원문 재검증·독립 검증 통과가 아니다.
Orca/Codex/Paseo 전체 Mac 실행 수집이라는 장기 목표 중 **기존 DB 목록을 모으는 첫 조각**이다.
Orca 추가 native 출처, Codex OTel/hook 및 Paseo 어댑터, 자동 all-Mac 검색/수집은 후속 범위이며
앱 이름을 입력해도 활성화되지 않는다. 현재 source·Controller·UI gate를 바꾸거나 우회하지 않는다.
실제 native 연결·Stop/종료·원본 수입·Controller attach와 독립 검토는 별도 검증이다.
