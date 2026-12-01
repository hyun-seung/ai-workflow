# 작업 경계의 공통 지침 확인

현재 AI는 **새 논리 작업** 시작 시 명시한 공통 checkout의 실제 내용과 필요한 선택 문서만 `scripts/workflow_refresh.py check`로 확인한다. 같은 목표의 후속 질문·재시작에는 같은 consumer/task와 저장된 선택을 재사용한다. consumer는 대화별로 구분한 호출자 선언 ID이며 인증 수단이 아니다. 새 작업에는 새 task ID를 사용한다. 사용자가 반복 라우팅 프롬프트를 붙일 필요는 없다.

최소 경로는 다음과 같다. 대상 프로젝트 cwd를 유지하고 공통 스크립트의 절대 경로를 사용한다. 가상 경로의 `workflow-refresh` 디렉터리는 먼저 Git·공통·대상 프로젝트 밖의 비공개 위치에 소유자 모드 `0700`으로 준비한다. 기존 실행 기록 디렉터리를 재사용하지 않는다.

```sh
python3 /example/ai-workflow/scripts/workflow_refresh.py check \
  --root /example/ai-workflow --project /example/product \
  --consumer conversation-A --task task-A \
  --state-dir /example/private/conversation-A/workflow-refresh \
  --document roles/backend-developer.md \
  --document .agents/skills/ai-role-backend/SKILL.md
```

core는 `AGENTS.md`, `projects/README.md`, `runtime/routing-brief.md`, `runtime/global-workflow.md`, 이 가이드다. 나머지는 실제 필요한 역할·스킬 문서만 `--document`로 고른다. 전체 역할을 읽거나 디렉터리를 검색하지 않는다. 응답의 `documents`는 `new/unchanged/changed/deleted/missing/unreadable`이며 `first_use`는 이전 읽기 선언 부재다. 첫 사용·변경된 필수 문서는 실제로 읽고, 누락·읽기 실패는 해결하거나 제한을 보고한다. unchanged는 같은 대화의 이전 읽기 선언에만 근거한다.

실제 읽기 후 같은 인자에 `ack --observation <check의 observation>`을 전달한다. 문서 선택을 생략하면 같은 task의 저장 선택을 사용한다. 변경된 선택은 `selection_conflict`이며 새 작업에서 명시적으로 고른다. `check`만으로 읽음·적용됨을 기록하지 않는다. ack는 정확한 관측 집합/해시에 바인딩되고 그 사이 내용이 바뀌면 `stale_observation`으로 거절한다. 읽을 수 없는 문서는 ack할 수 없다. 같은 ack의 재전송은 현재 내용이 같을 때만 성공한다.

이미 ack한 task의 check는 기준을 고정하고 달라진 내용은 `deferred`, `read_required: []`로 다음 작업에 미룬다. 승인·역할 선택·실행 중 snapshot을 갱신하지 않는다. 새 작업에서 필요한 변경 문서를 읽고 ack한다. 기존 footer에는 실제 `확인만/변경 문서 읽음·선언/동일 작업 재사용·변경 유예/미확인`을 짧게 보고한다. 도구의 선언을 이해·승인·별도 역할 실행 증명으로 표현하지 않는다.

Python API는 `refresh(action, root=..., project=..., consumer=..., task=..., state_dir=..., documents=None, observation=None)`이며 실패는 `RefreshError` 코드다. CLI 성공은 JSON/종료 0, 실패는 `{"error":"코드"}`/종료 2다. 비공개 `refresh.json`의 v1 스키마는 `{"schema":1,"binding":{"root":"정규 실제 경로","project":"정규 실제 경로","consumer":"대화 ID"},"tasks":{"작업 ID":{"selection":["상대 문서.md"],"detected":{"상대 문서.md":{"status":"readable","sha256":"64자리"}},"acknowledged":null}}}`다. 예시 selection은 축약했으며 실제로 core를 모두 포함한다. ack 후 acknowledged는 binding/task/detected의 SHA256 토큰이다. detected와 읽기 선언을 별도로 유지하며 다른 root/project/consumer 상태는 거절한다. 손상·누락은 읽음으로 취급하지 않는다.

한도는 선택 core 포함 32개, 문서 256 KiB, 전체 읽기 예약량 1 MiB, JSON 256 KiB·깊이 12, 최대 64 task와 저장 직렬화 128 KiB다. 한도 도달 시 실패하며 자동 삭제·이력 초기화는 없다. canonical 상대 `.md`만 허용하고 symlink·hardlink·특수 파일을 거절한다. 전용 디렉터리에는 `refresh.json`/`refresh.lock`만 허용하며 기존 locked/atomic IO로 소유자 `0600` 파일을 저장한다. 협력 호출의 쓰기는 비차단 잠금으로 직렬화한다. 동일 사용자에 의한 악의적 부모 경로 교체나 여러 문서의 동시 변경을 완전히 막는 보안 경계는 아니며, 관측은 파일별 시점 확인이다. 수정 후 원상복구된 중간 이력도 검출하지 않는다.

Git HEAD는 읽지 않는다. 브랜치·HEAD가 바뀌어도 선택 문서 내용이 같으면 unchanged이고, 미커밋/신규 파일 내용은 그대로 비교한다. 네트워크 최신성 증명·pull·다른 clone 갱신·앱 입력 가로채기·진행 중 대화 startup 주입·daemon·모델 호출은 없다. `startup.py`는 환경 발견 도구로 유지한다. Controller/Entry/정책/guard/승인/hook/DB와 연결하거나 기록을 재설정하지 않는다. 단위·CLI 검증은 실제 앱 전체 자동 적용이나 토큰 절감 증거가 아니다.
