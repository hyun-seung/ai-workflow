# 현재 지원 상태와 진단

이 문서는 현재 구현의 범위를 안내한다. 프로젝트의 실제 적용·권한·사용량 완료는 해당
작업의 근거로 따로 확인한다. 초기 설계와 실험 기록은 현재 지원표를 대신하지 않는다.

| 경로 | 구현된 범위 | 실제 적용 시 추가 확인 |
| --- | --- | --- |
| 공통 지침·역할 | 명시 checkout의 지침·역할 선택, version-aware 확인·읽기 선언 | 그 대화의 root/consumer/task와 적용 관측. 다른 대화의 읽기를 재사용하지 않음 |
| 시작 도구 | Orca/Paseo 가이드 선택과 읽기 전용 연결 조회 | 프로젝트·host·세션·권한. CLI 설치나 가이드 선택은 실행 준비 완료가 아님 |
| 관리 개발 흐름 | 수용한 Entry와 Orca 관리 제출·재조회 adapter, 단계별 결과 검사 | 요청별 수용·native 확인·한도·원래 완료 기준. Codex/Paseo의 Controller adapter는 unavailable |
| 단독 Codex 실행기 | 명시 실행·로컬 기록 | 앱 연결 실패의 자동 fallback이 아니며 앱 관리 세션 전체를 계측하지 않음 |
| 기록·사용량 | 명시 출처 수입·재처리, 지원 경로의 Stop 수집, 선택 구간 관측 | 해당 출처·소유·구간·Stop·DB 반영·replay와 누락. 기능 존재만으로 수집 성공을 선언하지 않음 |
| 다른 앱 관측 | Paseo의 한정된 읽기 전용 상태·요청/턴 관측 | Controller 수용·native 위임·요청 전체 사용량과 구별. 앱·버전별 실제 근거 필요 |

## 한 번에 확인할 때

환경 연결 진단이 필요한 작업에서 기존 [시작 명령](environments/README.md)에 옵션을 더한다.
매 메시지에 실행하지 않으며 이미 유효한 관측은 재사용한다.

```sh
python3 /example/ai-workflow/scripts/startup.py \
  --project /example/product --environment orca --diagnostics
```

기존 연결·가이드 선택 결과에 `diagnostics`만 추가한다. Python API는
`startup(..., include_diagnostics=True)`이며 기본값은 기존 출력을 유지한다.
`checkout`은 **실행한 도구가 속한 공통 저장소**의 VERSION 관측이다. 프로젝트 버전이나
해당 대화의 적용 버전이 아니며 publication/remote_latest도 unverified로 남는다.

`controller_adapter`는 구현 분류(`orca_managed` 또는 `unavailable`)이며 현재 요청의
실행 허가가 아니다. `conversation_applied_version`, `role_instructions_read`,
`request_consent_and_native_readiness`, `usage_collection`, `other_checkouts_updated`는
이 도구가 확인하지 않으므로 모두 `unverified`다. `next_checks`는 점검 항목이며 자동 실행하지 않는다.
기존 연결 오류·누락·timeout은 그대로 실패하며 진단을 위해 다른 앱으로 우회하지 않는다.

`personal_feedback_guide`는 공통 checkout의 개인 선호 안내 파일을 열지 않고 확인한다.
비어 있지 않은 일반 파일은 `present`, 없으면 `missing`, 빈 파일·링크·조회 오류는 `unverified`다.
`personal_preferences_applied`는 항상 `unverified`다. 진단은 개인 기록을 읽거나 수집기를 실행하지 않는다.

다음 조치는 현재 필요한 범위만 선택한다.

1. [갱신 확인](workflow-refresh.md)의 기존 관측을 대조한다. 새 논리 작업에서만 필요한
   문서를 확인·읽고 ack하며, 진행 중 작업의 승인·snapshot을 갱신하지 않는다.
2. 해당 작업의 역할·스킬 읽기와 [프로젝트별 선호 조회](../projects/README.md)를 구분한다.
   적용을 판단할 때는 해당 역할의 기준이 실제 변경이나 검토에 쓰였는지 대조한다.
   다른 대화의 관측이나 파일 존재만으로 적용을 확정하지 않는다.
3. 위임이 필요하면 [개발 진입 계약](development-workflow.md)에 따라 프로젝트·수용·native
   지원을 확인한다. 단순 로컬 작업에 진단용 worker를 추가하지 않는다.
4. 사용량 완료를 주장하려면 [Stop 수집](completion-hook.md)과 수입·replay의 실제 근거를
   대조한다. 원본·구간이 없으면 부분/미측정을 유지한다.

Git push, 다른 clone의 pull, 해당 대화의 지침 읽기는 각각 별도 행동이다. 이 진단은
다른 clone·대화를 자동 갱신하거나 앱 전체 적용을 인증하지 않는다. 원시 연결 출력과
프로젝트 경로는 비공개 작업 자료로 취급한다.
