# Spring Boot 전문 스킬 사용

Spring Boot 백엔드를 구현·수정하거나 해당 코드를 검토할 때 [백엔드 품질 기준](backend-quality.md)과
이 연결을 사용한다. 실제 스택은 빌드 파일에서 확인한다. 현재 seed는 Java 21·Spring Boot 4.x
대상이며 다른 major 버전에 호환된다고 가정하지 않는다.

## 선택 → 읽기 → 적용 → 검증

1. 대상 프로젝트 cwd를 유지하고 공통 저장소의 `scripts/skill_catalog.py select --role backend
   --tag spring-boot`를 호출한다. 검증자는 같은 명령의 role을 `verifier`로 지정한다. 이 명령은
   새 모델·worker를 실행하지 않는다.
2. 반환된 `spring-boot`의 실제 entrypoint, 고정 commit, `pilot`/`active`, 무결성과 `mode=skill`을
   확인하고 그 `SKILL.md`를 읽는다. 아래 표에서 현재 변경에 필요한 참조만 추가로 읽는다.
   같은 작업에서 버전·해시가 같은 읽기 근거는 재사용하며 전체 참조를 반복 주입하지 않는다.
3. 프로젝트 규칙과 충돌하는 원문 기본값은 아래 경계에 따라 제외하고 실제 구현/검토에 사용한다.
   스킬 이름만 선택한 것을 사용 완료로 기록하지 않는다.
4. [짧은 확인 기록](../templates/role-skill-review.md)의 ID/commit/모드, 실제 읽은 참조, 적용한 결정과
   코드/검사 근거·미검증을 기존 작업 결과에 통합한다. 별도 보고서를 기본으로 늘리지 않는다.
   요청 trace가 연결돼 있으면 기존 [사용 관측](trace-skills.md) 계약으로 기록한다.

| 변경 대상 | 설치된 entrypoint 기준 참조 |
| --- | --- |
| 서비스·DI·트랜잭션 | `references/spring-service-layer.md` |
| 엔티티·Repository·조회 | `references/spring-data-jpa.md` |
| Controller·바인딩·오류 응답 | `references/spring-webmvc-rest-api.md` |
| 테스트 작성·수정 | `references/testing.md` |
| 패키지·의존 경계 | `references/code-organization.md` |
| 아키텍처 검사·빌드 품질 도구 | `references/archunit.md`, `references/spring-boot-maven-config.md`; 실제로 해당 도구를 다룰 때만 |

미설치·비활성·무결성 실패·지원 버전 미확인은 그대로 알리고 스킬 적용을 중단한다. 다른 스킬이나
전역 설치로 조용히 대체하지 않는다. 새 checkout의 설치는 [관리 라이브러리](../skills/README.md)의
기존 installer 경로를 사용하며, 현재 스킬만 설치하려면 `install --id spring-boot --installer
<검토한 공식 helper 경로>`를 명시한다. 공개 catalog가 로컬 설치·모든 앱 적용을 증명하지 않는다.

## 원문보다 우선하는 프로젝트 계약

- 기존 패키지/레이어, 엔티티·Repository 명명, 공개 가시성, 주석 언어, 명시 타입/타입 추론과
  생성자/Lombok 규칙을 보존한다. 원문의 모듈 구조·`Entity` 접미사·`var`를 일괄 복사하지 않는다.
- 기존 DB별 트랜잭션 관리자·명시적 재시도·오류 전 commit·rollback·잠금 순서를 확인한다.
  모든 조회에 애너테이션을 붙이는 식으로 기존 계약을 교체하지 않는다.
- Command/Query/Result, DomainEvent/이벤트 publisher, 기반 엔티티·ID value object·`@Version`은
  현재 필요와 데이터 계약을 확인한 경우만 선택한다. 스킬을 사용했다는 이유로 자동 생성하지 않는다.
- HTTP 오류 형식·응답 필드·직렬화 계약을 ProblemDetail이나 예제 API로 바꾸지 않는다.
  예제의 의존성/설정 버전도 실제 프로젝트에서 확인한다.
- Testcontainers·Docker Compose·Taikai·포맷/커버리지 플러그인은 별도 도구 선택이다.
  원문을 읽었다는 이유로 설치·서비스 실행·일괄 포맷·CI 변경을 하지 않는다. 단위·컨테이너
  설정 시험으로 실제 DB commit·동시성·운영 API 동등성을 확인했다고 쓰지 않는다.

## 현재 검증 범위

고정 seed `e590576810bec72b20ed3d252eac43bfcd602551`의 진입점·참조·MIT 라이선스를 확인했다.
로컬 Java 21.0.7·Spring Boot 4.2.0/Spring 7.1.0 컨테이너에서 직접 생성/하드코딩 결함을 재현하고,
생성자 주입·설정 바인딩/실패·상태 유지·오류 전달의 다섯 확인 항목을 통과했다. 이는 `pilot`
사용의 한정 근거이며 전체 Spring/JPA/DB/API 호환성·제품 품질·시간/토큰 절감의 인증이 아니다.

이 연결은 실제 개발 AI가 선택·읽기·적용·근거 기록을 수행하도록 하는 역할 지침이다. 앱 입력
가로채기, Controller의 새 강제 단계, 외부 스킬의 자동 실행이나 전역 스킬 설치는 추가하지 않는다.
