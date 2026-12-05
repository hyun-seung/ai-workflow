# 작업 결과

UI는 [엄격 계약](../runtime/development-workflow.md#프론트엔드-선행-계약-plan-v3)의 결과를 연결한다. 기능/시각 품질/기준 일치/실기기, strict 활성/legacy 범위를 따로 적는다. 여섯 차원의 구체적 관찰·기준/현재 구현 이미지·같은 context, 전체/상세 실제 크기·확대 inspection, 수정 뒤 이전 지적/전체 정상 화면 재검토를 기록한다. 필수 실패·미확인·이미지 누락은 completed로 덮지 않는다. 합성 schema 검사와 실제 화면 판정을 구분한다.

PNG 캡처 근거는 완료 보고 전 호출자가 [명시적 사전 검사](../runtime/development-workflow.md#명시적-png-캡처-사전-검사)를 실행하고 manifest의 기대 receipt/page ID, 저장 wrapper·native/보존 PNG 경로와 SHA256, 명령·종료값·JSON 결과를 비공개 근거로 연결한다. 컨트롤러가 helper 호출을 자동 강제하지 않으며 기존 schema·이력은 유지한다. 메타데이터 일치를 진위·심미성·실기기 통과로 표시하지 않는다.

작업을 마친 뒤 아래 형식으로 응답한다. `<...>`를 결과로 바꾸고 선택 항목은 필요한 것만 남긴다. [변경 품질 기준](../principles/change-quality.md)으로 설명과 실제 변경·검증 근거를 대조한다. 실행하지 않은 검사나 확인할 수 없는 사용량을 만들어 적지 않는다. 이 양식 자체는 파일 저장이나 외부 게시를 지시하지 않는다.

## 필수

- task_id: <입력과 동일한 작업 ID>
- status: <completed / partial / blocked>
- summary: <무엇이 달라졌고 어디까지 확인했는지>
- artifacts: <변경 파일·문서·결과물의 참조와 필요한 버전, 없으면 없음>

### checks

| 완료 기준 ID | 상태: pass / fail / unverified | 수행한 확인과 증거·대상 버전 | 판정 주체: 자체 / 별도 검증 |
| --- | --- | --- | --- |
| AC-01 | <상태> | <실제 명령·출처·결과 위치, 미검증이면 이유> | <주체> |

완료 기준마다 한 행을 작성한다. 실패 항목에는 기대 결과·실제 결과·재현 또는 확인 방법을 추가한다. 기준 밖의 개선 제안은 실패와 구분한다. 산출물 변경 이후에도 증거가 유효한지 확인한다.

### remaining

- UI 작업 관측: <[ui-report](../runtime/work-brief.md#브라우저-실행-전-ui-plan-실행-후-ui-report-선택) 입력/결과 참조와 exact plan_hash/case_id. 실제 준비/이동/대기/테스트/캡처/검토/재시도 ms·calls/screenshots/reused_captures/output_bytes를 관측한 만큼만 기록. 0과 unknown, 예정과 수행, 현재/재사용 근거, 직접 판단 actor와 독립성을 구분. 겹친 phase 합산·토큰 환산 없이 missing/fail·cleanup·미지원 범위를 남기고 strict gate를 유지>

- <미완료·실패·미검증 항목과 다음 조치, 없으면 없음>
- <blocked이면 아래 blocker에 원인과 해소에 필요한 조치를 작성>

### usage

- 상태: unavailable
- 사유: <실행 도구의 측정 자료가 없거나 아직 확인되지 않음>

측정 자료가 있을 때만 위 상태를 `measured` 또는 `partial`로 바꾸고, 출처·작업/시도/세션 식별자·측정 범위·실제 수치·집계 기준을 기록한다. 부분 측정이면 누락 범위를 적는다. 같은 세션 기록을 다른 작업과 공유하면 중복 합산하지 않도록 표시한다.

## 상황에 따라 작성

### proportional_delivery

- <선택한 처리 범위와 실제 사용 가능한 첫 전달, 제품 결함/증거 누락/도구 실패의 구분. 새 검사와 정확한 ref·snapshot·조건에 묶인 재사용 검사를 구분하고 검사당 실행 owner를 한 명으로 명시>
- <검증 전용이면 새 reviewer 실행/AC 판정과 재사용 작성자 자체 검사를 분리. verification_scope_complete는 새 검토 범위이며 과거 failed/exhausted/partial Controller의 완료로 해석하지 않음>
- <필요할 때만 관측한 writing/test/browser/review/coordination/wait의 start/end/duration과 근거. 모르면 null, 겹친 시간은 합산하지 않음. critical path·실제 overlap·queue/tool/user wait·조율 마감을 구분. guard 점유 시간은 추론/코딩 시간이 아니며 토큰·절감률 추정 없음. 별도 보고서/수집기는 필수 아님>
- <계획상 ready 병렬 후보와 실제 실행·지원 범위를 구분. 순차 이유와 ordinary plan 내부 동시 검토 미지원·Batch read/read 배타 제한 중 해당 항목만 보고>

### skills

- <실제 사용한 ID·버전·skill/reference-only, 확인한 규칙·실행·발견/수정·재검증과 미확인. [짧은 기록 양식](role-skill-review.md)을 통합할 수 있다. 설치만으로 사용했다고 적지 않음>

### blocker

`status`가 `blocked`일 때 작성한다. 일부 작업을 수행했더라도 허용된 범위에서 더 진행할 수 없으면 사용한다.

- 원인: <정보 부족 / 선행 작업 / 권한·환경 / 범위·설계 충돌 / 예산 / 기타>
- 확인·시도한 내용: <실제 수행한 내용, 없으면 없음>
- 필요한 조치와 담당자: <해소에 필요한 자료·결정·환경과 전달 대상>

### concerns

- <완료 기준에 영향을 주는 위험이나 완료를 막지 않는 개선 의견. 기준에 영향이 있다면 해당 checks·remaining에도 반영>

### decisions

| 결정 | 대안별 장단점 | 선택과 근거 | 남은 위험·재검토 조건 |
| --- | --- | --- | --- |
| <중요한 결정> | <검토한 대안만 간결하게> | <선택과 확인 가능한 근거> | <해당하는 경우> |

### handoff

후속 담당자가 있을 때만 [다섯 항목](README.md#다음-담당자에게-먼저-전달할-내용)으로 목표·결정·현재 상태·검증·다음 행동을 먼저 전달한다. 위 artifacts/checks/remaining/decisions의 정확한 항목을 참조해 중복 본문을 줄인다. 활성 실행·승인 한도·실패·미확인과 재개 조건은 생략하지 않는다. 다음 담당자가 없으면 이 절을 생략한다.

### improvement

- 선택적 [경험 평가·기록](../runtime/workflow-experience.md): <명시 평가할 때만 기존 근거·선언 효과·근거 완전성·후보 자격·한계·비공개 불변 기록 참조. 작은 작업은 생략하며 기본 재수집·자동 채택 없음>

- 관찰한 반복 문제·근거: <실패·재작업·측정된 비용 등>
- 개선 가설·비교 방법: <작은 변경과 동일한 품질 기준>

개선 제안은 별도 작업의 후보이며, 현재 업무를 벗어난 수정이나 추가 모델 호출을 자동으로 승인하지 않는다.

선택적 technical_design 결과: <정확한 reviewed version/artifact/source/requirements/readiness digest와 author/reviewer execution refs, AC별 pass/fail/unverified, blocking/advisory 및 질문 owner/해결 상태. 이전 blocking 지적 재확인, 자체 tests·독립 기능 검토·UI/device·lifecycle/usage와 각각 구분. stale/누락과 미검증을 완료로 쓰지 않는다.>


선택적 [엄격 결과 연결](../runtime/development-workflow.md#선택적-엄격-결과-연결-v1)은
기계 verdict를 정확한 `pass|fail|unverified`로, 설명을 별도 basis로 작성한다.
developer 자체 검사 pass 뒤 미래 독립 검토 AC의 unverified는 보존해 reviewer로 넘긴다.
최종 reviewer는 모든 원래 AC pass가 필요하다. 자체 검사 fail/unverified·fail AC·필수 미해결 finding은 통과로 쓰지 않는다.
원래 AC·role/stage/snapshot·native/source 및 receipt 일치를 상태 변경 전에 검사하고,
문장형 판정이나 충돌은 오류로 돌려 현재 custody를 유지한다. unchecked fallback과 과거 기록 정정은 하지 않는다.
내용 검토·Controller 완료·부모 종료/Stop/사용량 마감을 구분하며 지원 범위 밖 조합은 명시 거부한다.


필수 checked 요청은 기존 typed result report를 complete_report/--result-report로 제출한다. canonical_report_sha256은 동일 읽기에서 검증한 parsed object의 digest이며 raw 파일 hash가 아니다. 실제 admitted stage의 checked_results와 result_omissions를 보고하고 설정만으로 완료를 주장하지 않는다.
