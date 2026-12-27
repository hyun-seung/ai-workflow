# 프로젝트 정적 분석

[백엔드 준비·제출 검사](backend-quality.md#개발-전-준비와-제출-전-변경분-검사)에 연결한다.
대상 저장소의 지침·빌드 설정·CI에서 필수 검사와 실제 실행 범위를 먼저 확인한다.

## 설정 확인

`prepare --project "$PROJECT_ROOT"`의 `analysis`를 확인한다. 설정만 다시 확인할 때는 아래 명령을 쓴다.
이 단계는 루트와 명시된 하위 모듈의 설정만 읽는다. 프로젝트 스크립트나 빌드 도구를 실행하지 않는다.

```sh
python3 -B "$WORKFLOW_ROOT/scripts/backend_check.py" analyze --project "$PROJECT_ROOT"
```

| 대상 | 확인하는 설정 | 선택 가능한 검사 예시 |
| --- | --- | --- |
| Gradle | `build.gradle`·`build.gradle.kts`의 직접 선언 | `gradle:checkstyleMain`, `gradle:pmdTest`, `gradle:spotbugsMain`, `gradle:spotlessCheck` |
| Maven | `pom.xml`의 직접 등록된 build/plugins | `maven:checkstyle:check`, `maven:pmd:check`, `maven:spotbugs:check`, `maven:spotless:check` |
| Java 컴파일러 | 컴파일 옵션에 명시된 `-Xlint` | `gradle:compileJava`, `maven:compiler:compile` |
| Ruff | `.ruff.toml`, `ruff.toml`, `pyproject.toml`의 Ruff 설정 | `ruff:check` |

루트 후보는 `candidates`, 모듈별 후보는 `modules`에서 확인한다. 검사 ID 옆에는 선언이 있는 파일이
표시된다. `detected`는 어느 한 곳에 후보가 있다는 뜻이다. 빈 모듈도 결과에 남는다.

- Maven은 기본 `modules`를 따라간다. 하위 모듈의 부모 경로와 좌표가 조회한 POM과 모두 일치할 때
  상속 가능한 직접 선언을 포함한다. 상위 집계 목록에만 있거나 `relativePath`가 비어 있으면 상속으로
  간주하지 않는다. 외부 부모, 프로필, 속성 치환, `pluginManagement`만의 선언은 해석하지 않는다.
- Gradle은 `settings.gradle` 또는 `settings.gradle.kts`의 문자열 `include`와 기본 디렉터리 구조를
  지원한다. 루트의 `allprojects`와 `subprojects` 블록을 구분한다. 동적 설정, 별칭, 외부 스크립트,
  사용자 정의 경로와 플러그인의 실제 적용 상태는 빌드 설정에서 별도로 확인한다.
- 링크·상위 경로로 하위 모듈을 탐색하지 않는다. 최대 64개 모듈, 깊이 12단계, 파일별 2 MiB,
  전체 설정 8 MiB를 넘거나 지원하지 않는 선언이 발견되면 `unverified`가 될 수 있다.

후보가 없거나 기존 래퍼·전용 명령이 필수라면 프로젝트가 정한 방식으로 검사한다.
도구 설치·규칙 변경·자동 포맷·CI 등록을 추가하지 않는다.

## 실행과 판정

실행 권한과 신뢰를 확인한 프로젝트에서만, 후보 ID와 이미 설치된 실행 파일의 절대 경로를 지정한다.
예시는 `modules`의 `apps/orders`에 Checkstyle 후보가 있는 경우다. 루트 후보를 실행하려면
`--module`을 생략한다. 하위 모듈의 검사 ID를 루트에 자동으로 적용하지 않는다.

```sh
python3 -B "$WORKFLOW_ROOT/scripts/backend_check.py" analyze --project "$PROJECT_ROOT" \
  --module apps/orders --run gradle:checkstyleMain --executable /path/to/gradle
```

- 한 번에 한 검사만 선택한다. Gradle은 오프라인·데몬 비유지로 실행한다. 모듈 지정 시
  `:apps:orders:checkstyleMain`처럼 정확한 경로로 호출하고 같은 경로의 실행 표식을 확인한다.
  루트 호출은 같은 이름의 하위 모듈 작업을 포함할 수 있다. Maven은 선택한 디렉터리에서 오프라인·비재귀로 실행한다. Ruff는 지정 디렉터리에서
  수정과 캐시를 끄고 검사한다. 빌드는 프로젝트 코드·의존 작업을 실행하고 산출물을 쓸 수 있다.
  오프라인 옵션이 네트워크 격리를 보장하지 않는다. 별도 환경이나 모듈 한정이 필요하면 원래 절차를 따른다.
- 기본 출력은 검사 ID, 설정 파일 해시, 실행 상태와 종료 코드다. 상세 로그가 필요한 경우에만
  비공개 환경에서 `--show-output`을 붙인다. 원문은 공개 기록으로 옮기지 않는다.
- `command_succeeded`(0)는 명령 성공이다. 실제 검사 범위와 경고·실패 무시 설정을 대조한다.
  `command_failed`(1)는 도구의 비정상 종료다. 규칙 위반과 환경·의존성 문제를 나눠 처리한다.
- `execution_unverified`는 건너뜀·캐시·실행 표식 부족 등으로 새 검사를 확인하지 못한 상태다.
  `configuration_changed`는 설정 재확인이 필요하다. 도구 누락·120초 초과·출력 합계 2 MiB 초과 등은
  `unverified`다. 세 상태 모두 종료 2이며 필수 검사를 미완료로 남긴다.
- [검증자](backend-review.md#기존-검증자가-확인할-내용)는 기존 결과의 실제 소스·빌드 도구·의존성·
  설정·검사 범위가 일치할 때 재사용한다. 출력한 설정 해시만으로 동일성을 판단하지 않는다.
  변경 지적은 위치와 영향을 확인하고 수정 후 영향받은 검사를 다시 한다.

## 동적 Map 검토 순서

`review`의 Java `dynamic_map` 후보는 선언 위치(`declaration_line`)와 대표 근거(`reason`, `evidence_line`)를
함께 표시한다. 같은 메서드에서 이름이 하나로 구분되는 지역 변수·인자에 대해 다음 순서로 읽는다.

| `context` | 확인할 내용 |
| --- | --- |
| `key_dependency` | 문자열 키 조회가 조건식에 쓰이거나 결과를 직접 형변환한다. 누락·타입 변경이 업무 판단에 미치는 영향부터 확인한다. |
| `boundary` | MyBatis 매퍼 인터페이스 선언, Jackson `JsonValue`, 직렬화 호출 형태가 있다. 동적 값이 변환 이후까지 전파되는지 본다. |
| `key_read` | 고정 키를 읽는다. 읽은 값의 용도와 실제 데이터 구조를 확인한다. |
| `unknown` | 선언 외에 분류 근거가 부족하다. 필드·중첩 타입·다른 메서드로의 전달은 호출부를 확인한다. |

한 선언에 여러 근거가 있으면 대표 한 곳만 표시한다. 변경 행 검사에서는 선언 또는 대표 근거의 변경을
본다. 구문 분석만 사용하므로 타입 해석, 별칭 추적, 전체 사용처 검증은 포함하지 않는다.
[DTO와 동적 JSON 기준](backend-boundaries.md#dto와-동적-json)에 따라 판단하고 자동 반려나 일괄 변환에 쓰지 않는다.
