# 백엔드 품질 스킬 선택과 적용

[백엔드 품질 진입점](backend-quality.md)에서 현재 변경에 필요한 경우만 읽는다.
현재 요청·프로젝트 계약·기존 필수 검증이 우선한다.

## 품질 스킬 선택과 실제 적용

구현·리팩터링·검토의 책임·중복·추상화 수준을 다룰 때 [역할별 선택](../skills/README.md)에
`--tag code-quality`를 포함해 `clean-code`를 선택한다. 구현 역할은 `backend`다.
검증자는 role을 `verifier`로 바꾸고, 설계자는 `architect`를 쓴다. 의존 방향·책임 경계의
설계 판단이 필요할 때만 `--tag architecture`로 `architecture-patterns`를 추가한다.
선택은 새 모델·에이전트를 실행하지 않는다. 실제 entrypoint·고정 버전·상태·무결성을 확인한다.

- `clean-code`는 `skill` 모드다. 원본 `SKILL.md`와 언어 참조를 읽고, 작성은
  `references/principles.md`, 검토는 `references/review.md`, 리팩터링은
  `references/refactor.md`, AI 구현은 `references/ai-assisted-coding.md` 중 필요한 자료만 읽는다.
  같은 작업의 버전·해시가 같은 읽기와 유효한 검사 근거는 재사용한다.
- `architecture-patterns`는 `reference-only`다. entrypoint의 책임·의존 방향·검증 경계 관점만
  참고하며 더 큰 예제는 필요할 때 읽는다. 기존 프로젝트를 DDD·헥사고날·새 모듈로 일괄 전환하지 않는다.
- Java 로그를 변경할 때만 `prepare --tag logging`으로 `logging-patterns`를 추가한다. `reference-only`
  시범 자료이며 [로그와 관측](backend-boundaries.md#로그와-관측)이 우선한다. 원문의 SLF4J 인자
  평가·예외 중복·문맥 수명 항목을 필요한 만큼 읽는다. JSON 기본 전환·Logstash 의존성·새 요청 ID·
  모든 단계의 로그·전체 MDC 삭제 예제를 그대로 도입하지 않는다. 개인정보 허용 범위·레벨·수집
  계약은 프로젝트에서 확인하며 JSON의 토큰 절감 주장도 실측 없이 채택하지 않는다.
  [후보 비교와 적용 범위](../skills/backend-logging-review.md)를 참고한다.
- 설치·읽기만으로 적용했다고 쓰지 않는다. 변경 위치의 문제·영향, 선택한 작은 수정과
  보존할 계약, 전후 검사·남은 제한을 기존 작업 결과에 연결한다. 코드 냄새 이름은 설명을
  돕는 참조이며 코드만 붙여 지적을 대신하지 않는다. 책임 혼재·중복의 실제 변경 파급을 확인한다.

원문의 일반 조언에는 다음 적용 경계가 우선한다.

1. **인터페이스를 모든 경계에 만들지 않는다.** 구체 클래스가 책임을 명확히 표현하면 그대로 쓴다.
   실제 구현 교체나 외부 의존 격리 등 현재 필요한 경계가 있을 때만 도입 이유를 확인한다.
   mock을 만들거나 레이어 모양을 맞추기 위한 `X`/`XImpl`, 포트·어댑터의 일괄 생성은 피한다.
2. `if`·`switch`·인자·필드·줄 수만으로 합격/반려하지 않는다. 입력 거부·유한한 유형 분류는
   명확한 분기로 표현할 수 있다. 반복 판단·중첩·독립 변경 이유·잘못된 상태를 근거로
   메서드 이동·타입화·클래스 분리를 선택하며 전달 전용 층과 원시값 래퍼를 일괄 추가하지 않는다.
3. 원인과 입력을 오류에 넣으라는 조언보다 프로젝트의 비노출·공개 오류·트랜잭션 계약을 우선한다.
   원본 Throwable 비보관이 필요하면 안전한 진단 경계에서 허용된 메타데이터만 남긴다.
   인증·관측의 이동도 오류 우선순위·잠금·commit/rollback·자원 반환 동작을 보존해야 한다.
4. Git이 없는 프로젝트나 기존 사용자 변경은 담당 범위와 파일 snapshot으로 구분한다.
   원문의 clean-tree·commit·stash·undo·중단 지시만으로 기존 작업을 되돌리거나 승인된 수정을
   멈추지 않는다. 작은 동작 보존 단계로 진행하고 실패 원인을 수정·재검증한다.
5. 검사는 변경 영향과 프로젝트 지침에 맞춘다. 사소한 단계마다 전체 회귀·TDD·새 도구를
   강제하지 않으며, 새 위험·실패·변경이 없는 유효한 실행은 재사용한다. 필요한 동작 검증과
   필수 독립 검토는 유지한다. 선택 가능한 패턴·문체는 제출을 막는 이유로 만들지 않는다.

스킬 미설치·비활성·무결성 실패는 알리고 적용을 중단한다. 원본을 임의 수정하거나 다른
전역 스킬로 대체하지 않는다. 초기 설치는 출처 검토 후 한정 시범인 `pilot`이며 실제 과제
결과와 함께 판단한다. 자동 CI·새 Controller gate·앱 입력 가로채기는 이 연결에 포함하지 않는다.


## 참고한 외부 방법과 적용 범위

2026-12-08 원문 검토에서 [Superpowers 작업 검토](https://github.com/obra/superpowers/blob/main/skills/subagent-driven-development/task-reviewer-prompt.md)의
요구 충족/품질 구분, [SivaLabs Spring 지침](https://github.com/sivaprasadreddy/sivalabs-agent-skills/blob/main/skills/spring-boot/SKILL.md)의
스택별 참조 분리, [architecture-patterns](https://github.com/wshobson/agents/blob/main/plugins/backend-development/skills/architecture-patterns/SKILL.md)의
책임·의존 경계 관점을 선별해 통합했다. 이 방법 참고와 [고정 Spring 전문 스킬의 실제 선택·사용](backend-spring.md)은
구분한다. 지침만으로 설치·호환성/품질 효과 검증이 되지는 않는다. 외부의 자동 위임·모델 선택·
전체 구조 재설계·고정 도구/커버리지 정책은 가져오지 않는다.
원본 스킬의 실제 도입·승격은 [유지관리 절차](skill-maintenance.md)의 고정 버전·라이선스·대표
과제 검증을 별도로 따른다. 정적 분석·포맷·아키텍처 검사 도구는 프로젝트에 맞게 선택하며
이 지침만으로 설치하거나 CI·기존 코드를 일괄 변경하지 않는다.

2026-12-14에는 [Superpowers의 제한된 검토 입력](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/skills/requesting-code-review/SKILL.md),
[Trail of Bits의 변경 영향 검토](https://github.com/trailofbits/skills/blob/c8b882174a4a67ef0ff56ea9eb1f02fd62e764e5/plugins/differential-review/skills/differential-review/SKILL.md)와
[속성 기반 테스트](https://github.com/trailofbits/skills/blob/c8b882174a4a67ef0ff56ea9eb1f02fd62e764e5/plugins/property-based-testing/skills/property-based-testing/SKILL.md),
[Context Engineering의 결과 평가](https://github.com/muratcankoylan/Agent-Skills-for-Context-Engineering/blob/9f062cad10b9d2d46c0aa4206b025be6bb5a85b1/skills/evaluation/SKILL.md)를
방법 참고로 선별했다. 별도 에이전트·종합 보고서·매 응답 전체 재검사·새 평가 모델·고정 점수/표본 수는
도입하지 않는다. 원문 스킬 설치·실행이나 실제 품질·시간·토큰 개선을 확인한 결과가 아니다.
