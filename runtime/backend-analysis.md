# 프로젝트 정적 분석

[백엔드 준비·제출 검사](backend-quality.md#개발-전-준비와-제출-전-변경분-검사)에 연결한다.
대상 저장소의 지침·빌드 설정·CI에서 필수 검사와 실제 실행 범위를 먼저 확인한다.

## 설정 확인

`prepare --project "$PROJECT_ROOT"`의 `analysis`를 확인한다. 설정만 다시 확인할 때는 아래 명령을 쓴다.
이 단계는 지정한 디렉터리의 설정만 읽는다. 프로젝트 스크립트나 빌드 도구를 실행하지 않는다.

```sh
python3 -B "$WORKFLOW_ROOT/scripts/backend_check.py" analyze --project "$PROJECT_ROOT"
```

| 대상 | 확인하는 설정 | 선택 가능한 검사 예시 |
| --- | --- | --- |
| Gradle | `build.gradle`·`build.gradle.kts`의 직접 선언 | `gradle:checkstyleMain`, `gradle:pmdTest`, `gradle:spotbugsMain`, `gradle:spotlessCheck` |
| Maven | `pom.xml`의 직접 등록된 build/plugins | `maven:checkstyle:check`, `maven:pmd:check`, `maven:spotbugs:check`, `maven:spotless:check` |
| Java 컴파일러 | 컴파일 옵션에 명시된 `-Xlint` | `gradle:compileJava`, `maven:compiler:compile` |
| Ruff | `.ruff.toml`, `ruff.toml`, `pyproject.toml`의 Ruff 설정 | `ruff:check` |

`detected`와 `not_detected`는 후보 유무만 표시한다. 상속 POM·프로필·별칭·공통 빌드 플러그인·
다른 모듈과 동적으로 정한 설정은 놓칠 수 있다. 선언이 실제 활성화됐는지 확인한다.
후보가 없거나 기존 래퍼·전용 명령이 필수라면 프로젝트가 정한 방식으로 검사한다.
도구 설치·규칙 변경·자동 포맷·CI 등록을 추가하지 않는다.

## 실행과 판정

실행 권한과 신뢰를 확인한 프로젝트에서만, 후보 ID와 이미 설치된 실행 파일의 절대 경로를 지정한다.
예시는 Gradle에서 운영 코드의 Checkstyle 검사가 필요한 경우다.

```sh
python3 -B "$WORKFLOW_ROOT/scripts/backend_check.py" analyze --project "$PROJECT_ROOT" \
  --run gradle:checkstyleMain --executable /path/to/gradle
```

- 한 번에 한 검사만 선택한다. Gradle은 오프라인·데몬 비유지로 실행하며 같은 이름의 하위 모듈
  작업도 선택될 수 있다. Maven은 오프라인·비재귀로 해당 목표를 실행한다. Ruff는 지정 디렉터리에서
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
