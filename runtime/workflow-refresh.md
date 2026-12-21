# 작업 경계의 공통 지침 확인

현재 AI는 **새 논리 작업** 시작 시 명시한 공통 checkout의 실제 내용과 필요한 선택 문서만 `scripts/workflow_refresh.py check`로 확인한다. 같은 목표의 후속 질문·재시작에는 같은 consumer/task와 저장된 선택을 재사용한다. consumer는 호출자가 선언한 관측 범위 ID이며 인증 수단이 아니다. 일반 대화는 대화별로 구분하고, 설치 시 명시한 반복 예약은 그 예약 전용 consumer를 사용할 수 있다. 새 작업·예약 실행에는 새 task ID를 사용하며 새 실행자는 이전 실행의 ack를 자신의 읽음으로 해석하지 않는다. 사용자가 반복 라우팅 프롬프트를 붙일 필요는 없다.

최소 경로는 다음과 같다. 대상 프로젝트 cwd를 유지하고 공통 스크립트의 절대 경로를 사용한다. 최초에는 아래 명령에 `--prepare-state`를 추가한다. 명시한 기존 canonical 부모는 현재 사용자 소유의 `0700`이어야 하며 Git·공통·대상 프로젝트 밖의 비공개 위치를 선택한다. 도구는 그 아래 빠진 `workflow-refresh` leaf 하나만 정확한 `0700`으로 만든다. 부모를 추측·재귀 생성하거나 기존 권한·내용을 고치지 않는다. 기존 실행 기록 디렉터리를 재사용하지 않는다.

```sh
python3 /example/ai-workflow/scripts/workflow_refresh.py check --version-aware --summary \
  --root /example/ai-workflow --project /example/product \
  --consumer conversation-A --task task-A \
  --state-dir /example/private/conversation-A/workflow-refresh \
  --document roles/backend-developer.md \
  --document .agents/skills/ai-role-backend/SKILL.md
```

최초 `check --prepare-state --version-aware --summary` 이후에는 위 ordinary check를 사용한다. 기존 유효 디렉터리는 재사용하며 다른 root/project/consumer binding은 이력을 덮어쓰지 않고 거절한다. 필요한 문서를 실제로 읽고 같은 인자로 `ack --version-aware --observation <반환된 정확한 observation>`을 호출한다. `ack --prepare-state`는 거절한다.

core는 `AGENTS.md`, `projects/README.md`, `runtime/routing-brief.md`, `runtime/global-workflow.md`, 이 가이드다. 나머지는 실제 필요한 역할·스킬 문서만 `--document`로 고른다. 전체 역할을 읽거나 디렉터리를 검색하지 않는다. 응답의 `documents`는 `new/unchanged/changed/deleted/missing/unreadable`이며 `first_use`는 이전 읽기 선언 부재다. 첫 사용·변경된 필수 문서는 실제로 읽고, 누락·읽기 실패는 해결하거나 제한을 보고한다. unchanged는 같은 대화의 이전 읽기 선언에만 근거한다.

새 task도 같은 binding의 이전 ack와 해시가 같으면 `read_required:[]`일 수 있다. 이때
`status:read_required`는 새 task의 ack 대기이며 전체 본문 재조회 지시가 아니다. 읽은 내용이
현재 대화에서 유효한지 확인해 재사용하되, 다른 consumer·worker의 읽기로 확대하지 않는다.

실제 읽기 후 같은 인자에 `ack --observation <check의 observation>`을 전달한다. 문서 선택을 생략하면 같은 task의 저장 선택을 사용한다. 변경된 선택은 `selection_conflict`이며 새 작업에서 명시적으로 고른다. `check`만으로 읽음·적용됨을 기록하지 않는다. ack는 정확한 관측 집합/해시에 바인딩되고 그 사이 내용이 바뀌면 `stale_observation`으로 거절한다. 읽을 수 없는 문서는 ack할 수 없다. 같은 ack의 재전송은 현재 내용이 같을 때만 성공한다.

이미 ack한 task의 check는 기준을 고정하고 달라진 내용은 `deferred`, `read_required: []`로 다음 작업에 미룬다. 승인·역할 선택·실행 중 snapshot을 갱신하지 않는다. 새 작업에서 필요한 변경 문서를 읽고 ack한다. 기존 footer에는 실제 `확인만/변경 문서 읽음·선언/동일 작업 재사용·변경 유예/미확인`을 짧게 보고한다. 도구의 선언을 이해·승인·별도 역할 실행 증명으로 표현하지 않는다.

Python API는 `refresh(action, root=..., project=..., consumer=..., task=..., state_dir=..., documents=None, observation=None, version_aware=False, prepare_state=False)`이며 실패는 문자열 코드가 유지된 `RefreshError`이며 선택적 `reason`/`hint` 속성을 제공한다. CLI 성공은 JSON/종료 0, 실패는 `{"error":"코드"}`에 고정 `reason`/`hint`가 추가될 수 있으며 종료 2다. 비공개 `refresh.json`의 v1 스키마는 `{"schema":1,"binding":{"root":"정규 실제 경로","project":"정규 실제 경로","consumer":"대화 ID"},"tasks":{"작업 ID":{"selection":["상대 문서.md"],"detected":{"상대 문서.md":{"status":"readable","sha256":"64자리"}},"acknowledged":null}}}`다. 예시 selection은 축약했으며 실제로 core를 모두 포함한다. ack 후 acknowledged는 binding/task/detected의 SHA256 토큰이다. detected와 읽기 선언을 별도로 유지하며 다른 root/project/consumer 상태는 거절한다. 손상·누락은 읽음으로 취급하지 않는다.

한도는 선택 core 포함 32개, 문서 256 KiB, 전체 읽기 예약량 1 MiB, JSON 256 KiB·깊이 12, 최대 64 task와 저장 직렬화 128 KiB다. 한도 도달 시 실패하며 자동 삭제·이력 초기화는 없다. canonical 상대 `.md`만 허용하고 symlink·hardlink·특수 파일을 거절한다. 전용 디렉터리에는 `refresh.json`/`refresh.lock`만 허용하며 기존 locked/atomic IO로 소유자 `0600` 파일을 저장한다. 협력 호출의 쓰기는 비차단 잠금으로 직렬화한다. 동일 사용자에 의한 악의적 부모 경로 교체나 여러 문서의 동시 변경을 완전히 막는 보안 경계는 아니며, 관측은 파일별 시점 확인이다. 수정 후 원상복구된 중간 이력도 검출하지 않는다.

Git HEAD는 읽지 않는다. 브랜치·HEAD가 바뀌어도 선택 문서 내용이 같으면 unchanged이고, 미커밋/신규 파일 내용은 그대로 비교한다. 네트워크 최신성 증명·pull·다른 clone 갱신·앱 입력 가로채기·진행 중 대화 startup 주입·daemon·모델 호출은 없다. `startup.py`는 환경 발견 도구로 유지한다. Controller/Entry/정책/guard/승인/hook/DB와 연결하거나 기록을 재설정하지 않는다. 단위·CLI 검증은 실제 앱 전체 자동 적용이나 토큰 절감 증거가 아니다.


## 버전과 짧은 출력

새 논리 작업의 권장 CLI는 위 예시처럼 `--version-aware --summary`를 명시한다. 매 메시지마다 호출하지 않는다. Python API에는 선택 인자 `version_aware=True`가 추가됐다. 기본 False/기존 CLI 무옵션의 출력·토큰·상태는 그대로다. `--summary`는 status/observation/release/read_required와 관련 changed 경로, 달라진 current_observation만 출력하며 release의 sha256은 생략한다. 전체 API/CLI 출력은 옵션 없이 유지한다. 측정된 토큰 절감 수치가 아니다.

새 version-aware task만 선택 문서와 별도로 `release` 관측을 저장한다. VERSION은 Markdown CORE/selection에 추가하지 않는다. v1 record의 선택적 release는 `{"status":"readable","version":"0.0.1","sha256":"<64 hex>"}` 또는 missing/unreadable(status만), malformed(status/sha256)이다. release가 있는 record의 토큰은 기존 binding/task/documents에 release를 추가해 계산한다. 없는 record의 직렬화·토큰은 그대로며 옵션을 나중에 붙여도 과거 적용 버전을 소급 생성하지 않는다. VERSION 없는 root의 version-aware task는 missing을 바인딩하고 적용 숫자는 unknown이다.

check/ack에 같은 `--version-aware`를 사용한다. 관측 후 VERSION만 바뀌어도 ack는 stale_observation이다. ack한 task는 원래 release.applied를 유지하고 current를 별도로 보여주며 release나 선택 문서가 달라지면 deferred다. 새 task만 현재 release를 채택한다. 문서 읽기 선언·선택·승인·native/Controller 기준은 바꾸지 않는다. 현재 관측은 파일별 시점이며 변경 후 완전히 원복된 중간 이력은 탐지하지 않는다.

독립 로컬 확인: `python3 /example/ai-workflow/scripts/workflow_version.py --root /example/ai-workflow [--git]`. `local_version(root=..., git=False)`는 release/source/publication/remote_latest를 반환한다. root는 명시해야 하며 cwd는 대상 프로젝트 그대로 둔다. VERSION은 64 bytes 이하 단일 일반 파일, 정상 X.Y.Z와 선택적 마지막 LF만 지원한다. 누락·읽기 실패·링크·oversize·비정상 문법은 missing/unreadable/malformed로 표시하며 CLI 종료 2, 정상은 0이다. 오류에는 원문·개인 경로를 싣지 않는다.

`--git`만 선택적 로컬 exact-root 저장소의 revision과 tracked_dirty를 제한 시간으로 읽는다. 부모 저장소를 채택하지 않으며 untracked는 unverified다. 기본 refresh는 git을 읽지 않는다. publication/remote_latest는 항상 unverified이며 확인된 별도 출처 없이 최신 GitHub라고 주장하지 않는다. [릴리스 규칙](../CHANGELOG.md#release-rules)을 따른다.

## 다른 대화에서 v.unknown이 표시될 때

footer의 버전은 설치된 최신 이름이 아니라 **그 작업이 확인·읽기 선언한 적용 버전**이다. 소스가 갱신되어도 기존 작업의 적용 기록은 자동으로 바뀌지 않는다. unknown만으로 지침 미사용이나 workflow 미실행을 단정하지 않는다. 역할 적용·실제 실행·Controller 완료는 각각의 근거로 확인한다.

| 확인 결과 | 의미와 대응 |
| --- | --- |
| 기존 task record에 `release`가 없음 | 버전 기능 이전 또는 version-aware 없이 시작한 이력이다. 나중에 옵션을 붙여도 과거 버전을 만들지 않는다. 다음 **실제 새 논리 작업**에서 version-aware check와 읽기 후 정확한 ack를 연결한다. 숫자를 표시하려고 task ID를 바꾸거나 기존 기록을 삭제하지 않는다. |
| `release.current`는 readable, `release.applied`는 null | 현재 checkout 확인만으로 적용 선언이 생기지는 않는다. 새 version-aware 작업이면 필요한 문서를 읽고 같은 관측값으로 ack한다. 기존 legacy 작업이면 적용 미확인을 유지하고 현재 관측을 별도로 알린다. |
| 적용 또는 현재 관측이 missing/unreadable/malformed | 명시한 공통 root의 VERSION 존재·접근·문법과 링크 제한을 확인한다. 프로젝트 버전이나 README 숫자로 대체하지 않는다. |
| `check`가 `unsafe_state_directory` 또는 `refresh_failed` 등으로 실패 | 확인·ack 성공을 주장하지 않는다. 최초 상태 위치는 Git·공통·대상 프로젝트 밖의 소유자 전용 0700 전용 폴더로 준비하고 다른 보고서를 섞지 않는다. 기존 이력을 지우거나 재귀 권한 변경으로 해결하지 말고 실패 원인과 대상 경계부터 확인한다. |
| `release.applied.status=readable`인데 응답은 unknown | 도구 결과와 AI의 표시가 어긋난 경우다. 이미 유효한 적용 값을 사용하도록 응답을 바로잡으며 같은 확인·ack를 반복하지 않는다. |
| 다른 checkout·오래 열린 대화 | 해당 환경이 실제 참조하는 공통 root와 현재 관측을 확인한다. GitHub push는 다른 clone의 pull이나 기존 대화의 새 지침 읽기를 대신하지 않는다. 진행 중 승인·snapshot은 보존한다. |

진단은 해당 대화의 root/consumer/task와 기존 상태를 대상으로 좁힌다. 먼저 `workflow_version.py --root <명시한 공통 checkout>`의 로컬 관측과 기존 refresh 결과를 구분한다. 새 작업의 준비가 필요하면 위 최소 명령에 `--version-aware --summary`를 쓰고 실제 읽기 뒤 ack한다. 매 메시지 조회·전체 역할 재로딩·별도 진단 모델 호출은 추가하지 않는다. 이 표는 가능한 원인과 대응이며, 특정 다른 앱/대화의 실제 연결 검증 결과는 아니다.


## 상태 준비 실패의 진단

실패의 `reason`은 `missing`(첫 check에만 명시적 준비), `name`(정확한 workflow-refresh leaf), `location`(공통/프로젝트 밖), `parent`(기존 canonical owner-private 0700 부모), `owner`, `mode`(기존 leaf 0700), `not_directory`, `link`, `redirected`(경로 교체), `dedicated`(refresh.json/refresh.lock 외 파일), `binding`(원래 root/project/consumer), `state_file`(파일 형식·단일 링크·소유자·0600·크기·JSON), `path`(접근 경로)로 구분한다. 기존 error 코드 unsafe_state_directory/unsafe_path/invalid_directory/state_directory_not_dedicated/invalid_or_foreign_state 등은 유지한다. 고정 hint를 따라 해당 조건을 확인하고 이력을 보존한다. 기존 폴더를 재귀 chmod하거나 기록을 삭제하거나 숫자 표시를 위해 consumer/task를 바꾸지 않는다. 잘못된 CLI 인자는 값이나 원문 없이 invalid_arguments를 반환한다.

잘 파싱된 `check --version-aware` 실패도 명시 root의 VERSION만 독립 관측하여 release.current를 제공할 수 있다. release.applied는 null이며 준비·문서 읽기·ack 성공을 뜻하지 않는다. summary는 해시를 생략한다. VERSION 누락·접근 불가·문법 오류는 그대로 표시하고 root 추측·프로젝트 버전 대체는 없다. 성공 무옵션 출력·기존 상태/토큰 bytes는 유지한다.

생성은 descriptor-relative nofollow mkdir 및 경로 구성 요소의 inode 재확인으로 제한한다. 실패 후 이름을 unlink하거나 권한을 수리하지 않으므로 생성 도중 교체가 감지되면 빈 leaf가 남을 수 있다. 준비 호출은 제한적 umask를 임시 적용하고 즉시 복원하며, mkdir에만 umask 0을 적용해 새 leaf 0700을 보장한다. umask는 프로세스 전역이므로 임베딩 호출은 다른 스레드의 파일 생성과 직렬화해야 한다. 기존 locked/atomic 저장 경로와 한도는 유지되며 동일 사용자에 의한 악의적 동시 교체를 완전히 차단하는 보안 증명은 아니다.
