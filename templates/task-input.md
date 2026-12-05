# 작업 입력

UI 명시 계획에는 [plan v3 엄격 UI 계약](../runtime/development-workflow.md#프론트엔드-선행-계약-plan-v3)을 연결한다. Entry 전에 원래 필수 차원과 viewport/theme/content/state를 동결한다. 기준/현재 구현 이미지 참조·provenance, 전체/상세 실제 크기·확대 관찰, 수정 후 전체 정상 화면 재검토를 담당 범위에 넣는다. 미활성/legacy와 실기기 요구·지원 범위를 명시한다.

빈 양식이다. `<...>`를 실제 값으로 바꾸고 선택 항목은 필요한 것만 남긴다. 작성·판정 기준은 [작업 입출력 양식](README.md)을 따른다. 작성과 제출 전에는 [변경 품질 기준](../principles/change-quality.md)을 담당 범위에 적용한다.

직접 처리하는 작은 작업은 [네 줄 요청](README.md#직접-요청하는-작은-작업)을 사용해도 된다. 아래는 위임·기록을 연결할 때의 양식이다.

## 필수

기능 추가·UI 재구성은 아래 goal/scope/acceptance 안에 대상 사용자·현재 불편·핵심 행동·최소 흐름·후순위를 짧게 적는다. 사용자 요구·필수 의존성·선택 제안을 구분하고, 별도 메뉴/설정을 추가한다면 기존 흐름에 통합하기 어려운 이유를 남긴다. 별도 기획 문서를 기본으로 추가하지 않는다.

- task_id: <고유한 작업 ID>
- role: <실행 설정의 역할 ID>
- goal: <완료했을 때 달라져야 하는 결과>
- scope:
  - 포함: <대상 기능·자료·수정 경로>
  - 제외: <이번 작업에서 다루지 않는 범위>

### acceptance

| ID | 완료 기준 | 확인 방법 |
| --- | --- | --- |
| AC-01 | <관찰 가능한 결과> | <테스트·출처 대조·화면 확인 등> |

## 선택

- proportional_scope: <다음 새 작업의 direct small change / targeted independent review / verification-only continuation / complex development. 줄 수 대신 의미·위험·영향받는 UI/데이터/권한 계약과 선택 이유. 현재 동결 gate는 유지>
- first_pass: <첫 전달에서 사용할 수 있는 최소 흐름, 정상/빈 값/오류·재시도 중 관련 상태, AC별 확인과 남는 제한. 기존 담당자가 준비하며 별도 준비 역할은 기본 아님>
- fixture_readiness: <브라우저 전 실제 DTO/응답 schema 검증, 결정적인 fixture·fault injection 명령/기대 상태·정리 방법. 제품 결함/증거 누락/도구 실패 구분. 고정 입력이 준비된 범위만 무관한 구현과 겹침>
- verification_continuation: <구현 변경 없이 검증만 재개할 때 [v1 계약](../runtime/development-workflow.md#검증-전용-continuation-v1)의 원본 Controller/Entry 절대 경로와 정확한 SHA256, 원래 request·AC·파일·snapshot·작성자·남은 guard 예산. 지원 밖 형식은 명시 중단; dummy 구현/새 request 예산 금지>
- scheduling_reason: <기존 delegation 항목에 실제 선행 산출물·파일 소유·배타 자원·ready 집합을 연결. 이전 fixed1/역할 관례를 복사하지 않음. 순차가 불가피한 구체적 이유, ordinary plan 순차·Batch v1 배타 읽기/v2 명시 공유 읽기 구분. 안정된 API 계약의 분리 구현은 지원되는 Batch만 사용; 최종 검토는 완성된 동일 snapshot>
- parent_task_id: <상위 작업 ID>
- task_type: <development / research / design-review / writing 등>
- depends_on: <선행 작업 ID, 필요한 결과·계약과 인계 가능 상태>
- context: <인계가 필요하면 [다섯 항목](README.md#다음-담당자에게-먼저-전달할-내용): 목표·결정·현재 상태·검증·다음 행동. 기존 goal/acceptance/constraints 등과 겹치는 내용은 정확한 참조로 연결>
  - 필요한 확장: <관련 파일·심볼과 읽을 이유, 외부 입력의 실제 접근 경로·버전/해시, host 차이·미확인 등 이번 담당자에게 필요한 부분만>
- constraints: <기술·디자인·호환성·허용 환경 등>
- preparation: <새 요청은 예약 전에 원래 AC·변경 경로·영향받는 검사 범위를 정함. 현재 동결된 의무는 유지. [제한된 준비 도구](../runtime/work-brief.md) 참조>
  - checks: <각 검사 scope·fresh/reuse/unverified·이유·정확한 증거 파일#pointer와 snapshot. 실행 담당과 다음 역할의 새 판단을 구분하고 재실행 시 변경/실패/근거 부족 등 이유를 명시. 과거 snapshot 재사용은 적용 범위/한계 명시; 미검증을 통과로 바꾸지 않음>
  - ui_readiness: <UI 관련 시 기준 이미지·데이터 계약 준비·수정 후 독립적인 전체 정상 화면 검토. 새 캡처와 유효한 현재 캡처 재열람을 구분하고 기존 strict UI gate 유지>
  - ui_verification_plan: <브라우저 전 [ui-plan](../runtime/work-brief.md#브라우저-실행-전-ui-plan-실행-후-ui-report-선택)의 exact 입력/hash. 현재 source/기준·viewport/theme/content/state·환경/의존성, 필수 AC/case·변경/공유 component 매핑·local/shared 확대 이유·owner·fresh/reuse/functional/unverified. 소유 session/이동/결정적 readiness·유한 timeout·cleanup·manual/unavailable 지원 범위를 명시하고 원래 상호작용과 독립 전체 정상 화면 검토를 유지>
  - bounded_read: <필요한 파일·pointer만 inspect; plan은 선언 누락 확인이며 완료 판정 아님. manifest는 명시 목록의 metadata만 요약하며 보존 의무·불변성을 증명하지 않음>
- skills: <필요한 경우 역할 적용 스킬의 접근 가능한 경로, 원본 ID·버전·사용 모드, 스택·선택 이유. 설치·권한과 실제 사용 여부는 별도 확인>
- execution_profile: <공급자 / 모델·effort 요청값과 사용자 선택 근거 / native 기본값 사용 여부 / 실제 확인값·출처 또는 unknown. 실행 설정을 자동 적용하지 않음>
- delegation: <여러 작업을 배정할 때만 작성. [병렬 정책](../runtime/parallelism.md) 참조>
  - 결정 근거: <유효 delegation_decision_maker, 실제 승인 참조와 더 좁은 사용자 제한>
  - 작업 단위: <각 unit의 원래 AC, snapshot 파일, reads/writes, 배타 공유 자원, depends_on; Batch plan v1은 읽기도 배타, 새 v2는 읽기만 공유. 쓰기/읽기 양방향·prefix 충돌과 독립 후보/순차 관계>
  - native 용량: <공식 지원·관측 capacity·출처·observer 또는 unknown. 미확인을 unavailable로 바꾸지 않음>
  - 동시성 선택: <호환 가능한 ready 집합, 선택한 최대 상한과 이유, 현재 ready/occupied 수. [Batch](../runtime/development-workflow.md#의존성에-따른-선택적-batch-v1) 사용 시 버전·선택 hash·수용 참조·reserve가 반환한 정확한 guard access_mode/reads/writes>
  - 담당 경계·선행 조건: <동일 파일 수정은 한 담당자. 독립 병렬 후보와 선택 이유>
  - max_active_workers: <조율자가 관리하는 모든 요청·Run의 합계 동시 상한. 환경 한도 안에서 정하며 고정 기본값 없음>
  - max_dispatches_per_request: <후속 배정·재시도를 포함한 누적 상한>
  - 적용 방식: <dispatch_guard.py와 같은 조율자의 공유 비공개 ledger. 관리 경로 밖의 실행까지 통제한다고 주장하지 않음>
- execution_permissions: <필요할 때 [권한 인계 양식](execution-permissions.md)의 허용 범위·실제 설정·준비 근거·남은 차이를 첨부. 권한 부여 설정이 아님>
- escalation: <계약 변경 등 담당 범위를 벗어나는 판단이 필요할 때 전달할 내용과 대상>
- deliverables: <산출물 형태와 합의된 전달·보관 위치>
- cleanup: <이번에 만드는 서버·임시 공간이 있을 때만 생성 목적·소유권·유지/종료·보관/삭제 권한과 담당>
  - auto_cleanup: <Y / N. 기본 Y, 보관본·권한·종료가 검증된 정리 계획에만 적용>
  - 완료 연결: <임시 공간이면 정확한 대상·보관본·정리 권한 근거와 관련 배정 ID. [정리 계획](../runtime/completion.md)을 완료 시 만들고 결과와 함께 제거/보류 상태 보고>
- additional_checks: <이번 acceptance에 포함하지 않는 선택적 확인과 이유. 미수행을 숨기지 않음>
- budget:
  - 예상 범위·단위·근거·불확실성: <정보가 없으면 미정>
  - 배정 한도·집계 단위: <합의된 경우만 작성>
  - 중단·재계획 조건: <반복 실패·의존성 변경·한도 도달 시의 조치>

## 결과 요청

선택적 `dispatch_brief`: <기존 guard start의 `--dispatch-brief` private owner0600 manifest 절대 경로.
[v1 계약](../runtime/work-brief.md#선택적-dispatch-brief-v1)에 따라 root/project/consumer/task,
request/operation/role/actor, core+선택 문서, 실제 읽은 정확한 refresh observation,
명시 JSON artifact SHA256/pointer/values를 기록한다. 원래 task·필수 참조는 축약하지 않는다.
worker는 필요한 지침·추가 증거를 참조 경로에서 읽고 미접근은 조율자에게 알린다.
준비와 native 실행/종료/usage 증거를 구분하며 옵션 생략은 기존 경로다.>

동일한 `task_id`로 `status`, `summary`, `artifacts`, 완료 기준별 `checks`, `remaining`, `usage`를 반환한다. `status`는 `completed / partial / blocked`, `checks`는 `pass / fail / unverified`를 사용한다. 모든 완료 기준이 통과한 경우에만 `completed`로 보고한다. `blocked`이면 `blocker`에 원인·시도한 내용·필요한 조치와 담당자를 적는다. 미측정 사용량은 `unavailable`로 표시한다. 중요한 결정이나 다른 역할의 작업이 필요하면 해당 내용만 추가한다. 함께 전달된 결과 양식이 있으면 그 형식을 따른다.

선택적 technical_design: <[v1 계약](../runtime/development-workflow.md#명시-기술-설계-계약-v1)의 risk reason/triggers/user_control, 원래 AC/source, readiness method/role/prepared_input, 정확한 artifact version/hash 및 design author/reviewer native refs/findings. UI 시안과 별도이며 unsupported 조합은 admission 전에 거절한다.>


새 supported admission 선택: `result_requirement="required"`. 역할은 version/verdict/basis와 정확한 receipt/stage/native/source/result를 담은 typed report를 반환한다. 개발자 self_test pass와 후속 검토 AC unverified는 구별하고, 최종 검토자는 원래 모든 AC pass 및 required unresolved 없음이 필요하다.
