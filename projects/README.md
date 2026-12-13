# 프로젝트별 지침 연결

처음 연결하는 사용자는 [처음 시작하기](../GETTING_STARTED.md), 설정을 맡은 AI는 [프로젝트 전체 연결 절차](../runtime/project-onboarding.md)를 따른다. 판단·역할·실행·검증·기록의 기능별 연결 상태와 실제 검증 상태를 구분한다.

현재 구현 범위와 적용 오류를 확인할 때는 [지원 상태·진단](../runtime/support-status.md)을 사용한다.
공통 checkout 버전, 그 대화의 적용 관측, 역할 읽기, native 지원과 사용량 수집 성공은 각각 확인한다.

개발 기본 흐름을 사용할 프로젝트에서는 사용자가 한 번 수용한 `.ai-development-policy.json`과 [진행 컨트롤러](../runtime/development-workflow.md)를 연결한다. 현재 AI가 의미 판단과 native 실행을 맡고, 도구가 개발·독립 검토·수정 단계와 증거 연결을 검사한다. 정책 파일을 사용자 동의나 native 권한의 증명으로 간주하지 않는다.

배정 방식·한도는 [하네스의 결정 주체 설정](../runtime/harness.md#배정-방식과-한도의-결정-주체)으로 고른다. 공통 기본값은 조율자이며 프로젝트의 `.ai-workflow-harness.json`에서 사용자 결정으로 바꿀 수 있다. 실제 [승인 범위와 기존 선택](../runtime/development-workflow.md#지속-승인과-요청별-한도)은 별도로 확인하고 재사용한다. 개인의 선택 기록은 로컬에 보관하며 새 복제본에 다른 사용자의 위임 승인을 배포하지 않는다.

개인 기본값으로 여러 프로젝트에서 사용하려면 [전역·계정별 공통 연결](../runtime/global-workflow.md)을 선택할 수 있다. 실제 Codex home과 override를 확인하고 기존 지침을 보존하며, 프로젝트별 기능 설정과 구분한다.

공통 규칙은 이 저장소에서 재사용하고, 코드 구조·개발 규칙·테스트·저장소 간 계약은 대상 프로젝트에서 관리한다. 도구가 이 저장소를 자동으로 읽는다고 가정하지 않는다.

Paseo·Codex 앱 적용과 여러 PC의 실행 결과를 모으는 지원 범위·다음 설계는 [다른 앱 적용과 결과 수집](../runtime/cross-app-feedback.md)을 참고한다. 지침 재사용과 자동 수집·전송은 별도 연결이다.

역할별 전문 방법은 [스킬 연결](../skills/README.md)을 따른다. 공통 저장소의 해당 `roles/` 문서와 `.agents/skills/ai-role-<역할>/SKILL.md`를 실제 접근 가능한 절대 경로로 전달하고, 프로젝트 스택·기준 시안·상태/API 계약·검증 명령을 함께 준다. 원본 라이브러리는 공통 저장소의 선택기로 조회하며 다른 프로젝트에서 자동 발견된다고 가정하지 않는다. 사용자 프로젝트의 기존 스킬은 유지관리의 자동 삭제 대상이 아니다.

새 프로젝트나 임시 실험 폴더를 만드는 판단과 완료 후 보관·정리는 [작업 공간 생성·보관·정리](../runtime/workspace-lifecycle.md)를 따른다. 기존 프로젝트 지침을 연결하는 것과 새 공간을 생성하는 것을 구분한다.

## 도구별 지침 연결

| 용도 | Codex | Claude Code |
| --- | --- | --- |
| 프로젝트 지침 | 루트와 필요한 하위 폴더의 `AGENTS.md` | `CLAUDE.md`; 지원 버전·설정에서는 `AGENTS.md`도 직접 로드 |
| 프로젝트 설정 | `.codex/config.toml` | `.claude/settings.json` |
| 프로젝트 스킬 | `.agents/skills/` | `.claude/skills/` |
| 주제별 절차 | 필요한 문서를 링크하고 작업에 맞게 읽기 | `.claude/rules/`의 경로별 규칙 또는 필요한 문서 링크 |

폴더를 모두 만들 필요는 없다. Codex의 하위 지침은 상위 지침을 함께 읽고 충돌할 때 더 구체적인 지침을 적용하며, 파일 발견 범위·크기 제한은 [공식 AGENTS.md 문서](https://learn.chatgpt.com/docs/agent-configuration/agents-md)를 확인한다. 스킬 위치는 [공식 사용자화 문서](https://learn.chatgpt.com/docs/customization/overview)를 따른다. 이 저장소의 `roles/`는 공통 역할 문서이며 도구의 native agent 정의로 자동 등록되지 않는다.

Claude Code의 직접 `AGENTS.md` 로드는 v2.1.277 이상에서 도입됐고, 상위 `CLAUDE.md`·설정·내장 플러그인 상태에 따라 달라진다. 지원되지 않거나 기존 `CLAUDE.md`를 유지해야 하면 그 파일에서 `@AGENTS.md`로 연결할 수 있다. 실제 로드 여부를 확인하고 같은 규칙을 두 파일에 복제하지 않는다. import는 본문을 함께 로드하므로 토큰 절감 수단은 아니다. [Claude 메모리](https://code.claude.com/docs/en/memory), [설정 폴더](https://code.claude.com/docs/en/claude-directory) 기준이며, 실제 설치 검증을 대신하지 않는다.

공유할 결정·검증 명령은 해당 프로젝트 문서에 남기고 상시 지침에는 필요한 링크만 둔다. 민감한 내부 자료는 공개 저장소로 옮기지 않고 승인된 비공개 문서와 접근 경로를 연결한다.

## 상위 폴더 아래 복수 저장소

가상 구조:

    product/
      AGENTS.md
      .ai-workflow-startup.json
      backend/
        AGENTS.md
        .git/
      mobile/
        AGENTS.md
        .git/

상위 지침에는 공통 목표·API/데이터 계약·저장소별 담당 범위·통합 완료 기준을 둔다. 각 저장소 지침에는 실제 경로·언어/도구 버전·개발 규칙·테스트 명령·생성물·변경 금지 범위를 둔다. 양쪽 저장소에 걸친 업무는 상위 조율자가 의존성·계약 변경·통합 검증을 취합한다.

[시작 설정 양식](../templates/project.startup.json)은 가상 backend/mobile 경로를 사용한다. 실제 구조를 확인한 뒤 바꾸며, 지정한 지침 파일이 없으면 시작은 오류다. 이름만 보고 저장소 경로나 테스트 방법을 추정하지 않는다. 상위 폴더 자체가 Git 저장소일 필요는 없다.

scripts/startup.py --project <상위 폴더>는 공통·환경 가이드와 상위/자식 지침 경로를 구분해 반환한다. 해당 도구의 지침 기능이나 역할별 작업 전달에 필요한 문서를 명시적으로 포함한다. 한 저장소 담당자에게 다른 저장소의 불필요한 내부 자료를 모두 전달하지 않는다.

이 최소 구성은 명시한 상대 경로·문서 존재와 경계를 확인할 뿐, 실제 Git remote·작업 공간·테스트 성공·환경 등록을 확인하지 않는다. 각 환경 가이드에서 target을 확인한 뒤 작은 읽기 전용 업무부터 적용한다.

실제 프로젝트의 절대 경로·등록 ID·계정·원문 실행 자료는 해당 프로젝트 또는 합의한 비공개 위치에 둔다. 이 공개 저장소에는 범용 지침과 가상 연결 예시를 유지한다.

기술 문서는 [설정 양식](../templates/documentation-project.json)에 프로젝트 문서 루트·명시 허용 파일·출처·검토자·반영자·백업·환경을 두고 [공통 절차](../runtime/technical-documentation.md)를 연결한다. Git이나 외부 서비스는 필요하지 않다.
