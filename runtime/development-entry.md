# 독립 구현·검토 개발의 진입 계약

공통 AGENTS.md가 연결하는 복합 개발의 상세 진입 요약이다. 작은 수정·직접 처리에는 필요한 자체 검사만 적용한다. 명시 opt-in이 필요한 계약과 새 eligible 요청의 필수 선택은 아래 항목대로 구분하며 기존 동결 요청의 승인·한도·필수 gate를 유지한다. 이 문서를 읽거나 정책 파일을 만든 사실만으로 위임 권한이 생기지는 않는다.

## 진입과 배정

- 독립 구현·검토가 필요한 개발 요청은 현재 AI가 조율한다. 프로젝트의 `.ai-development-policy.json`을 사용자가 명시적으로 수용했고 컨트롤러가 지원하는 native 도구를 확인했다면 [기본 개발 흐름](development-workflow.md)의 실행 전 예약 → 실제 native 실행 → 개발자 구현·자체 검사 → 별도 검증자 → 필요한 수정·재검증 → 결과 종합을 연결한다. 현재 안전한 예약 adapter는 Orca 관리 경로이며 Codex·Paseo는 unavailable로 남긴다. 대화·작은 수정·직접 처리 지시는 직접 처리한다. 정책이 없으면 적용 가능한 공통·프로젝트 선택을 먼저 확인하고, 선택도 없을 때만 최초 프로젝트 범위·한도를 선택받는다. 같은 정책을 매 요청 다시 묻지 않는다. 한 번의 모호한 동의를 지속 허용으로 확대하거나 설정 파일을 실제 보안 승인으로 취급하지 않는다.
- 해당 복합 개발은 현재 AI의 의미 판단 후 `development_workflow.py entry`를 호출한다. 정책 파일과 명시 수용 기록을 분리하고, 미수용은 최초 범위·한도 선택(opt_in_required), native 미확인은 native_check_required로 연결한다. 유효한 동일 요청 선택은 재사용하며 마감에는 `report`로 누락·독립 검토를 검사한다. 상세 API는 [개발 진입 계약](development-workflow.md#명시적-개발-진입과-보고)이며 앱 입력 자동 가로채기는 아니다.
- 배정 방식·한도의 결정 주체는 [하네스 설정](harness.md#배정-방식과-한도의-결정-주체)의 `delegation_decision_maker`를 따른다. 기본 `coordinator`는 조율자가 필요한 한도를 정하고, `user`는 유효한 기존 선택이 없을 때 사용자에게 묻는다. 현재 요청의 명시 지시·직접 처리·위임 금지·더 좁은 제한을 우선한다. 공통 `.ai-development-preferences.local.md`와 프로젝트 `.ai-development-consent.local.md`는 실제 승인 범위의 근거이며 설정값을 덮어쓰는 스위치가 아니다. 기존 Entry 수용 기록·native 확인·실행 중 한도 고정은 유지하며, 기본값만으로 위임 권한이나 사용자 동의를 만들지 않는다. 상세 운영은 [지속 승인 재사용](development-workflow.md#지속-승인과-요청별-한도)을 따른다.

## 역할·설계·결과·사용량

새 복합 개발의 프론트/백엔드/혼합 역할과 조건부 시안·사람 선택·화면 검토는 [명시 역할 계획](development-workflow.md#명시-역할-계획-선택적-v3)을 Entry에 전달해 고정한다. 기존 v2 이력은 이동하지 않는다. 실제 별도 실행·같은 AI의 관점·승인된 시안 재사용을 구별하며, 화면 검토와 독립 기능 검토를 각각 보고한다. 직접 처리 지시는 우선하고 필수 검토와의 충돌을 숨기지 않는다.

새 기술 구조·권한·데이터·외부 계약·복구 변경의 명시 opt-in은 [기술 설계 계약](development-workflow.md#명시-기술-설계-계약-v1)을 따른다. 현재 AI가 근거·risk triggers·사용자 선택·검증 준비를 기록하며 required에서는 실제 별도 설계 작성/독립 검토 뒤 구현을 예약한다. UI 시안과 최종 기능 검토는 별개이며 생략한 기존 경로를 설계 검토 완료로 표현하지 않는다.

다음 새 설계의 [검토 방법](design-review.md)은 원래 요구·현재 코드에서 먼저 기준을 세우고 중요한 주장에 반례·실제 근거를 대조한다. 작은 변경의 자체 점검과 같은 모델의 별도 세션 검토를 구분하며 다른 모델을 기본 호출하지 않는다. 수정 재검토는 원래 한도·필수 지적·변경 영향에 맞추고 AI 간 합의를 정확성 증명으로 쓰지 않는다.


새 eligible 일반 developer/reviewer 및 unplanned Batch 요청에는 현재 AI가 admission 전에 `result_requirement="required"`를 선택·고정하고 역할에 typed result report 제출 책임을 전달한다. 지원하지 않는 조합은 알리고 unchecked fallback으로 바꾸지 않는다. 직접/작은 요청과 과거 omitted 요청은 유지하며 앱 자동 가로채기가 아니다. 상세 API는 runtime/development-workflow.md를 따른다.

새로 등록한 Orca/Codex 작업의 전방 사용량 수집이 필요하면 [Stop 수집 가이드](completion-hook.md)의 명시 operation opt-in과 사전 등록/준비 검사를 사용한다. 응답 레코드 자동 연결은 [새 operation 선택](completion-hook.md#새-operation의-자동-응답-수집-v5v6)의 native-default/동시성1과 기존 technical admission을 함께 지킨다. 기존 작업 소급·후속 배정 상속·전체 사용량 완료로 해석하지 않는다.
