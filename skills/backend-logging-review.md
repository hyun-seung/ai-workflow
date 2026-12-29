# 백엔드·로깅 스킬 검토

2026-12-29 공개 GitHub API와 고정 commit의 원문을 확인했다. stars는 저장소 전체의 누적
관심도이며 해당 스킬의 사용량·품질·효과 측정값이 아니다. 심층 후보는 아래 세 개로 제한했다.

| 후보 | 저장소 stars | 판단 |
| --- | ---: | --- |
| [ECC Java Coding Standards](https://github.com/affaan-m/ECC/blob/b5aa19e15c8fd370319ea22f8d1104d42aa0af34/skills/java-coding-standards/SKILL.md) | 331,217 | MIT. 생성자 주입·타입·테스트 기준은 기존 Java/Spring 지침과 중복된다. 전체 프레임워크를 추가하지 않는다. |
| [Logging Patterns](https://github.com/decebals/claude-code-java/blob/049043449da59b04dc8fa9967466b171be5e49a7/skills/logging-patterns/SKILL.md) | 793 | MIT. SLF4J·문맥 수명·예외 중복을 필요한 때 참조하는 `reference-only` 시범으로 선별했다. |
| [Logging Best Practices](https://github.com/boristane/agent-skills/blob/8aa14dd16a1340a6049e6d7cd58e2ed52333a550/skills/logging-best-practices/SKILL.md) | 131 | 원문은 MIT를 표기한다. 요청별 큰 이벤트·많은 업무 필드·info/error만 사용하는 기본 규칙은 현 로그 계약과 충돌해 설치하지 않는다. |

기존 [clean-code](https://github.com/patbaumgartner/clean-code-skill/tree/5ea0da5ccf8b671c88c9a8e25e830dcf5449a447)는
관측 당시 stars 2개였고 설치한 commit과 같았다. 유지 이유는 현재 역할과의 적합성이며 인기가 아니다.

## 선별한 범위

선택 방법과 원문보다 우선할 제한은 [스킬 사용](../runtime/backend-skill-usage.md)에,
작성·검토 기준은 [로그와 관측](../runtime/backend-boundaries.md#로그와-관측)에 둔다.
새 참고 자료는 `backend`·`verifier`의 `logging` 태그로만 선택한다. 다른 설치에서는 원본의
[관리 설치와 무결성 확인](../runtime/skill-maintenance.md)이 별도로 필요하다.

원문의 JSON 토큰 절감 주장은 채택하지 않았다. 로그 형식·레벨·개인정보·요청 ID는 기존 계약을
유지한다. `{}`에 전달하는 표현식의 실행과 실제 문자열 포맷 비용을 구분한다.
[SLF4J 공식 FAQ](https://www.slf4j.org/faq.html#logging_performance)도 함께 확인한다.
supplier 지원은 실제 SLF4J 버전·메서드로 판단하며 메서드 호출 결과를 미리 만든 뒤 supplier에
넣는 것을 지연 평가로 간주하지 않는다.

가상 Java 사례에서 비활성 로그의 인자 평가와 가드, 정상/예외 종료의 중첩 문맥 복원을 시험하고
선택기의 역할·태그·무결성을 검사한다. 시범 상태를 유지하며 재수정·시간·토큰 개선은 실제 후속
업무에서 확인한다.
