# 저장소 자동 회귀 검사

[Repository checks](../.github/workflows/checks.yml)는 main push·PR·명시 실행에서
공개 fixture 검사를 실행하도록 구성되어 있다. Python 테스트 모듈은 이름 정렬 후 네 job에
겹침 없이 나누고 Node 검사를 별도 job으로 병렬 실행한다. 문서 전체 검사는 첫 Python job에서 한다.
workflow 파일 추가나 로컬 통과는 원격 CI 실행·통과의 증거가 아니다.

[Workflow lint](../.github/workflows/workflow-lint.yml)는 별도 workflow에서 actionlint 1.7.12로
Actions 구조·식·컨텍스트 범위를 검사한다. YAML 구문 파싱만으로는 이런 의미 오류를 확인할 수 없다.
이 job은 셸/Python lint 연동을 사용하지 않으며 기존 코드 테스트는 Repository checks가 맡는다.
Docker 사용법은 [actionlint 공식 문서](https://github.com/rhysd/actionlint/blob/v1.7.12/docs/usage.md#docker)를 따른다.

로컬에서 같은 검사 명령을 실행할 수 있다. 문서 파서는 `requirements-docs.txt`의 고정
버전을 격리 설치하고 해당 경로를 PYTHONPATH에 추가한다.

```sh
python3 scripts/workflow.py check --project .
python3 scripts/workflow_version.py --root .
python3 -m unittest discover -s tests -v
node --test tests/test_trace_frontend.cjs tests/test_paseo_observation.cjs
git diff --check
```

workflow 변경 전에는 같은 버전의 실행 파일로 다음을 확인한다. 설치 위치는 환경에 맞게
지정하고, 도구를 사용할 수 없으면 로컬 검사를 미실시로 보고한다.

```sh
actionlint -shellcheck= -pyflakes= .github/workflows/*.yml
```

README 배지는 각 workflow의 main 브랜치 상태를 보여 준다. Actions 전체 이력에는 과거
실패가 남으므로 실제 판정은 대상 commit·event·실행 attempt와 각 job의 결과를 함께 확인한다.

CI는 추가로 Git 추적 Markdown을 기존 `document_change.lint`에 전달한다. 로컬 링크의
파일 존재·마지막 개행·행 끝 공백을 검사한다. 원격 URL·anchor/query·HTML·wiki 등은
기존 [검사 범위](technical-documentation.md#자동-검사-범위)에 따라 건너뛰고 수를 출력한다.
문서 의미·anchor 정확성·시각 품질·원격 접근성을 인증하지 않는다.

실제 앱 접속·worker 실행·모델 호출·사용자 DB·Stop hook은 CI 대상이 아니다.
private 설정이나 보고서를 업로드하지 않으며 Actions 권한은 contents read로 제한한다.
기존 테스트가 사용하는 임시 파일·합성 영수증과 fake CLI는 실제 앱 검증과 구분한다.
CI의 Orca 실행 파일 발견은 임시 stub으로 고정한다. 이 파일은 실제 호출되면 실패하므로
설치된 Orca에 의존하지 않으며, mock을 빠뜨린 native 호출도 성공으로 처리하지 않는다.
현재 runner는 Python/문서 macOS 15·Python 3.14, Node Ubuntu 24.04·Node 22로 지정했으며
다른 OS·버전의 지원을 뜻하지 않는다. 로컬과 runner 버전이 다르면 결과를 구분한다.

Actions 설정은 공식 [checkout](https://github.com/actions/checkout/tree/v4),
[setup-python](https://github.com/actions/setup-python/tree/v5),
[setup-node](https://github.com/actions/setup-node/tree/v4)의 해당 major 사용법을 따른다.
major 태그는 고정 commit이 아니며 이후 도구 갱신은 실제 실행 근거와 함께 점검한다.
runner 라벨은 [공식 이미지 목록](https://github.com/actions/runner-images#available-images)에서
확인한 범위를 사용한다. job 실패 표시는 branch protection 설정을 대신하지 않는다.
