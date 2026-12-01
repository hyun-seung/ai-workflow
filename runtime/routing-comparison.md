# 직접 처리와 라우팅의 측정 비교

## 명시적인 before/after v3

기존 v1/v2 기본 동작과 출력은 유지한다. 같은 `compare_routing.py --project /example/project --manifest /example/private/comparison.json`에서 `version:3`을 명시하면 baseline/candidate를 비교한다. 별도 카운터 엔진 없이 기존 validate_usage, 해시 reference, 물리 구간 중복/겹침 검사와 품질 gate를 재사용한다.

manifest의 정확한 필드는 `version, case_id, criteria, conditions, baseline, candidate`다. 모든 reference는 `{"path":"/example/private/artifact.json","sha256":"64자리 소문자 hex"}`이며 실제 파일 바이트와 일치해야 한다. criteria는 **실행 전 동결한 공통 기준 파일 하나**다. conditions는 다음 정확한 JSON 필드를 가진 비어 있지 않은 문자열 선언이다.

```json
{"scope":"both: backend worker only, same included phases",
 "input":"same frozen input artifact hash and task requirements",
 "model_effort":"both declared example-model/low; compare observed contexts separately",
 "cache_order":"baseline first, candidate second; warm cache not controlled",
 "workflow_revision":"baseline revision-A, candidate revision-B",
 "known_differences":"workflow and run order differ; no causal attribution"}
```

baseline/candidate 각각은 기존 side와 동일한 `request_id, measurements, coverage, quality`만 받는다. measurements는 기존 native 메타데이터 reference 목록이다. coverage는 routing/selection/processing/handoff/integration/verification/rework/reporting 모두를 included/not_applicable/missing으로 명시한다. processing은 필수이며 v3의 routing은 두 scope 밖이면 not_applicable일 수 있다. quality는 `status:pass|fail|unverified`, `reviewer:self|independent|user`, `evidence:reference`다. 공통 scope가 실제로 호환되는지 판단하고 차이는 conditions에 기록한다. 선언과 해시는 collector 인증·조건 동일성 증명이 아니다.

출력 `sides.baseline/candidate.measured_tokens`는 input_tokens/output_tokens/cached_input_tokens/reasoning_output_tokens/total_tokens를 각각 보존한다. 캐시·추론은 부분집합이며 합계에 더하지 않는다. `candidate_minus_baseline_tokens`는 산술 차이, `candidate_minus_baseline_percent`는 차이/기준 합계×100이며 음수는 관측 감소다. 필수 phase·카운터가 하나라도 없으면 둘 다 null, 기준 합계 0이면 percentage만 null이다. 품질 실패/미검토는 성공한 절감으로 판정하지 않는다. 한 쌍은 반복 평가 후보일 뿐 인과성·일반 절감·구독 요금 근거가 아니다.

운영 순서: 범위·입력·기준·조건을 동결하고 서로 겹치지 않는 **독립된 두 native 실행**을 등록한다. 각각 native 종료 후 [명시 source 캡처](native-record.md)를 수행하고 [기존 trace import/replay](trace-usage.md)를 명시적으로 실행한다. 측정 상태와 정확한 physical key/구간을 검토한 뒤 reference를 작성하고 비교한다. 누락 phase는 missing으로 보고한다. worker-only 실험과 실제 전체 작업·조율자·승인 검토자의 비용은 구분한다. 과거 한 턴의 브라우저 A/B 시간은 두 token interval로 소급 구성하지 않는다. 미지원 앱/공급자는 unavailable이며 byte 추정·도구별 토큰 배분·전체 Mac 자동 수집은 없다.

수집 범위가 완전한 비교에서 품질 `fail`은 `quality_not_met`, 미확인 또는 자체 평가만 있는 경우는 `needs_quality_review`다. 수치가 줄어도 두 상태를 성공한 절감으로 보고하지 않는다. 캐시 입력을 뺀 입력량도 함께 확인한다. 합계 토큰의 감소와 캐시 제외 입력의 증가는 동시에 일어날 수 있으며, 이를 비용 절감으로 단정하지 않는다.

실제 저장 UI 증거를 전체 반복 열람하는 방식과 기준·변경 없음 근거를 재사용하는 방식의 두 fresh worker를 측정·수입·비교했다. 합계 감소가 관측됐지만 첫 실행의 이미지 뷰어 미확인으로 `needs_quality_review`를 유지했다. 한 쌍의 순서·캐시와 재시도 영향이 통제되지 않아 절감 효과는 미확정이다. 이는 저장 증거 재검토이며 실제 브라우저 렌더링·기기·전체 포탈 업무 비교가 아니다.

후속 관측은 두 방식 모두 같은 전체 이미지를 한 번 확인하도록 고정하고 A→B→B→A 순서의 네 fresh worker로 진행했다. 저장 증거 검토 의무는 모두 통과했지만, 한 짝은 `candidate_for_repeated_evaluation`, 반대 순서 짝은 `no_token_saving`으로 증감 방향이 달랐다. 방식별 합계 평균이 낮아도 캐시 제외 입력은 증가했고, 긴 지연도 제외하지 않았다. 실제 프로필은 같았지만 캐시·host 조건과 지침 재열람·보고 준비 등의 기여분은 분리 측정하지 않았으므로 안정된 토큰·시간 절감이나 비용 절감은 확인되지 않았다. 기존에 검증된 Stop 영수증·측정값을 재사용해 원본 재읽기 없이 DB 사본/실제 replay와 기존 기록 보존을 확인했다. 다음 확인은 별도 측정을 늘리기보다 실제 허용된 업무의 짧은 자료 전달·영향 기반 검증에 연결한다.

상태: 기존 native 측정 파일을 읽는 비교 도구와 가상 자료 검사, 위 제한된 v3 실제 반복 관측까지 확인했다. v1의 토큰 비교를 유지하고 v2에 [명시 시간·단가 추정](routing-metrics.md)을 선택적으로 연결했다. 요청 전체를 포함한 실제 직접 처리/라우팅의 짝지은 품질 평가와 일반화 가능한 절감 검증은 남아 있다. 이 단계가 새 모델·worker 실행이나 자동화 확대를 허용하지 않는다.

`scripts/compare_routing.py`는 두 실행의 **같은 완료 기준·명시한 수집 범위·품질 판정·중복 없는 측정 토큰**을 대조한다. 기존 [worker 기록](native-record.md), [조율자 턴 기록](coordinator-usage.md), [측정 검증과 물리 구간 검사](trace-usage.md)를 재사용한다. DB·원본·설정에 쓰거나 모델·네트워크·worker를 호출하지 않는다. 비교 도구를 매 요청의 라우팅 경로에 넣지 않는다.

## 실제 비교를 준비하는 순서

[비교 준비 묶음](../experiments/routing-pilot/README.md)에 짧은 설명·후속·작은 수정·복합 검토의 실제 사용할 가상 입력과 공통 완료 기준을 준비했다. [평가 양식](../templates/routing-evaluation.md)은 완료 후 작성한 파일을 `quality.evidence`에 연결하며, 빈 양식이나 준비된 기준만으로 품질 pass를 선언하지 않는다. 이 준비 묶음 자체는 비교 실행·모델 선택·추가 worker를 허용하지 않는다.

1. 같은 목표·완료 기준·출처 요구·검증 수준을 한 파일에 확정한다. 직접 처리와 라우팅 처리 모두 이 파일을 사용하고 SHA-256을 고정한다. 결과가 나온 뒤 기준을 낮추지 않는다.
2. 직접 처리와 라우팅 처리의 별도 실제 실행을 연결한다. 모델·effort·캐시 상태·입력 자료·지침 버전·실행 순서 차이를 평가 근거에 기록한다. 새 모델/worker는 구체적인 사용자 선택·한도·권한 준비 후에만 실행한다. 비교를 위해 같은 물리 실행을 두 방식의 결과로 재사용하지 않는다.
3. 추천·선택·본작업·인계·통합·검증·재작업·보고에 사용된 지원 native 턴을 기존 수집기로 기록한다. 현재 모델의 추천 판단이 본응답에 섞여 있으면 턴 전체로 수집하고 임의 비율로 나누지 않는다. 사용자 선택 이후의 조율·보고 누락도 포함한다.
4. 원래 완료 기준으로 결과를 검토하고 근거 파일을 작성한다. 작성 AI의 자체 점검(`self`)과 별도 검토(`independent`)·사용자 평가(`user`)를 구분한다. 사실·공식 출처·분량·이해 가능성·불필요한 추천·오분류·재작업을 평가한다. 평가자의 모델 호출도 비교 범위에 넣었는지 밝힌다.
5. [비공개 비교 양식](../templates/routing-comparison.json)을 채워 명시 호출한다. 지침·예상 절감률·테스트용 숫자를 실제 측정으로 넣지 않는다.

대표 사례는 작은 설명, 같은 주제의 후속 질문, 짧은 수정, 복합 설계 검토부터 고른다. 그림/병렬 준비나 모델 전환의 이점을 볼 때는 별도 승인된 실행 쌍을 추가한다. 쉬운 요청에서 추천·위임을 생략한 경우도 비교 대상이며 worker 생성 자체를 성공 기준으로 삼지 않는다. 한 쌍으로 일반화하지 말고 실행 순서·캐시 차이를 기록하며 유형별 반복 평가로 이어 간다.

## 입력과 보관

```sh
python3 scripts/compare_routing.py \
  --project /private/example/project \
  --manifest /private/example/comparison.json
```

경로는 가상 예시다. 양식의 0으로 된 해시는 자리표시자이며 실제 파일의 SHA-256으로 바꿔야 한다. 기준·품질 근거·측정 파일·manifest는 모두 Git·대상 프로젝트 밖의 소유자 전용 폴더 0700, 파일 0600에 둔다. symlink·비정상 파일·변경 중 파일은 거부하며 파일당 최대 8MiB다. stdout도 비공개 결과로 취급한다. 원본 세션 폴더를 탐색하거나 metadata에 들어 있는 source 경로를 따라 읽지 않는다.

각 `measurements` 항목은 다음과 같은 **기존 수집 파일** 참조다. source 원본의 해시 대신 이 입력 파일 자체의 해시를 사용한다.

```json
{"path":"/private/example/completion/worker.metadata.json","sha256":"실제 파일의 소문자 64자리 SHA-256"}
```

- worker: `kind=orca_codex_metadata`, `dispatch_usage`
- 조율자: `kind=orca_codex_coordinator_turn`, `turn_usage`(기존 version 2/3 포함)

요청 ID·명시 귀속·완료 구간·누적값 차분·증가분·합계를 기존 검사기로 대조한다. measured가 아닌 파일을 0으로 합산하지 않는다. 미측정 파일은 수입하지 말고 해당 단계의 `coverage`를 `missing`으로 남긴다. 측정 파일 참조는 방식당 최대 1,000개이며 같은 요청에 귀속되어야 한다.

## 단계별 수집 범위와 품질

두 방식 모두 아래 여덟 단계에 대해 `included`, `not_applicable`, `missing` 중 하나를 명시한다.

| 단계 | 포함할 범위 |
| --- | --- |
| `routing` | 처리 방식 판단·추천 |
| `selection` | 사용자 선택의 확인·기록·후속 상태 처리 |
| `processing` | 본 설명·개발·조사 |
| `handoff` | 위임 준비·지침 전달 |
| `integration` | 결과 수신·통합 |
| `verification` | 출처·테스트·결과 확인 |
| `rework` | 오류 보완·재시도 |
| `reporting` | 최종 보고·마감 |

`included`는 그 단계의 실행이 제공한 측정 구간에 포함됐다는 호출자의 선언이며 단계별 토큰 분배가 아니다. 여러 단계가 한 턴에 들어 있으면 턴을 한 번만 합산한다. 실제로 없었던 단계만 `not_applicable`로 표시하고, 실행했으나 측정하지 못한 단계는 `missing`으로 둔다. 본작업은 not_applicable일 수 없고 라우팅 방식의 routing도 마찬가지다. 선택·위임을 하지 않았다면 해당 단계는 not_applicable일 수 있다.

품질에는 `status: pass|fail|unverified`, `reviewer: self|independent|user`, 근거 파일 참조가 필요하다. 도구는 파일의 존재·해시와 입력 형식만 확인한다. 자연어 평가 내용의 타당성·평가자의 독립성·수집 완전성을 자동 증명하지 않는다. 따라서 결과도 **선언된 수집 완전성**과 **선언된 품질**로 표시한다. 평가 근거에는 각 단계의 included/not_applicable 판단과 알려진 누락·조건 차이를 함께 설명한다.

## 계산과 판정

- 같은 방식의 정확히 같은 물리 측정 재참조는 한 번만 합산한다. 같은 키의 상충값, 두 방식 사이의 같은 턴, 동일 세션의 겹친 구간·다른 사용량을 가진 동일 dispatch는 거부한다.
- 입력+출력=합계다. 캐시 입력·추론 출력은 이미 포함된 세부값이며 다시 더하지 않는다. 알 수 없는 세부값은 null을 유지하고 안전한 정수 범위를 넘는 합산은 거부한다.
- 측정 파일이 없으면 합계를 0 대신 null로 둔다. 어느 방식이든 missing 단계가 있으면 전체 토큰 차이도 null로 둔다. 부분 합계는 `measured_tokens`로만 표시한다.
- 시간은 병렬 worker 시간을 합치거나 native 구간의 최소/최대 시각으로 요청 전체 시간을 추측하지 않는다. v1의 시간·금액 결과는 null이다. v2는 [별도 근거와 범위](routing-metrics.md)가 있을 때만 시간 차이·토큰 단가 추정을 반환한다. 모델별 가격·캐시 과금이 달라 토큰 감소를 금액 감소로 바꾸지 않는다.

| `decision` | 의미 |
| --- | --- |
| `quality_not_met` | 어느 방식이든 필수 품질 실패. 절감 성공으로 채택하지 않음 |
| `incomplete_measurement` | 측정 없음 또는 알려진 단계 누락. 전체 절감 판정 보류 |
| `needs_quality_review` | 품질 미확인 또는 자체 평가만 있음 |
| `no_token_saving` | 선언된 전체 토큰이 줄지 않음 |
| `candidate_for_repeated_evaluation` | 두 방식 품질 통과·자체 평가 외 검토·선언된 범위 수집과 토큰 감소. 반복 평가 후보일 뿐 자동화 허용이 아님 |

`routed_minus_direct_tokens`는 라우팅−직접 처리다. 모든 결과의 `automation_allowed`는 false다. 검증되지 않은 최적 모델·가격 절감·일반화 정확도·학습 효과를 보고하지 않는다. 이 도구의 출력만으로 설정·허용 범위를 바꾸지 않는다.

## 검증과 다음 단계

18개 검사에서 가상 측정값의 합산·중복 제거, 두 방식의 물리 구간 충돌, worker/조율자 형식, 누락·품질 실패/미확인·자체 검토의 판정, 해시 변경·요청 불일치·카운터 상충/overflow, 비공개 CLI 경계와 읽기 전용 동작을 확인했다. 수치는 코드 검사 전용이며 실제 성능 결과가 아니다.

후속 v2의 신규 지표 검사 25개도 확인했다. 실제 짝지은 기록 수집과 사용자/독립 품질 평가, 여러 사례·반복·조건 차이 분석, 요청 전체 시간·단가 적용의 실제 근거, 이득이 있는 유형에 대한 명시 제한 자동화가 남아 있다. 공식 입력/선택 UI와 현재 대화의 모델 전환 지원은 [통합 개발 순서](../learning/development.md)의 별도 연결 과제다.
