# 첫 제출 뒤 백엔드 재수정 측정

측정에 동의한 프로젝트에서 같은 완료 기준의 작업 한 건에 하나의 키를 쓴다. 담당 조율자 한 명이
실제 제출과 사용자 피드백을 확인해 기록한다. 수정이 없는 작업도 첫 제출부터 포함한다.
대화를 자동 수집하지 않으며, 사용자 확인을 기다리려고 작업을 멈추거나 추가 답변을 요구하지 않는다.

## 준비와 제출에 연결

대상 프로젝트에서 `WORKFLOW_ROOT`에 공통 checkout 경로, `PROJECT_ROOT`에 대상 저장소 루트,
`PRIVATE`에 Git 작업 트리 밖의 사용자 전용 디렉터리(0700)를 지정한다. [백엔드 검사](backend-quality.md#개발-전-준비와-제출-전-변경분-검사)에
아래 옵션을 더한다. 예시의 `work-01`은 같은 프로젝트에서 재사용하는 비공개 작업 키다.

| 시점 | 기존 명령에 추가할 옵션 | 결과 |
| --- | --- | --- |
| 구현·검토 준비 | `prepare`에 `--work work-01 --records-dir "$PRIVATE"` | 새 작업은 `new`. 기존 작업은 현재 상태만 조회 |
| 실제 사용자 수정 시작 | 위 개발자 준비 명령에 `--correction omission` 추가 | `active`로 전환하며 시간 측정 시작 |
| 첫 제출 또는 재제출 | `review`에 `--submit work-01 --records-dir "$PRIVATE"` 추가 | 검사한 해시를 직접 연결하고 `pending`으로 전환 |

일반 검사에는 제출 옵션을 넣지 않는다. 예를 들어 다음 명령은 사용자에게 제시할 파일의 검토를
마친 뒤 실행한다. Git 이력이 없으면 [전체 행 검사](backend-quality.md#git-이력이-없는-프로젝트)를 명시한다.

```sh
python3 -B "$WORKFLOW_ROOT/scripts/backend_check.py" review --project "$PROJECT_ROOT" \
  --submit work-01 --records-dir "$PRIVATE" -- src/Order.java tests/OrderTest.java
```

`rework.action`은 `start`, `submit`, `resubmit` 중 실제 기록한 동작이다. 같은 시작이나 제출을 곧바로
반복하면 `recorded=false`로 유지한다. 수정 시작 없이 바뀐 해시를 제출하거나 수정 중 직전과 같은
해시를 내면 기록을 거부한다. 검사 누락이나 실패 시 쓰지 않는다. 검사 후 기록에 실패하면
검사 결과를 보존하고 `rework.status=unverified`와 종료 코드 2를 반환한다.

## 중단과 수용

[기록 도구](../scripts/backend_rework.py)의 명령을 다음 함수로 줄여 쓴다.

```sh
backend_rework() {
  python3 -B "$WORKFLOW_ROOT/scripts/backend_rework.py" --project "$PROJECT_ROOT" --records-dir "$PRIVATE" "$@"
}
```

- `backend_rework status work-01`의 `first_snapshot`과 `latest_snapshot`은 최초·최근 제출 파일 집합의 해시다.
  사용자가 작업 전체를 명시적으로 수용하면 그때 검토한 제출본의 해시로
  `backend_rework accept work-01 --snapshot "$REVIEWED_SNAPSHOT"`을 실행한다.
  도중에 재제출됐다면 `submission_changed`로 거절한다. 새 해시로 바꿔 재시도하지 않는다.
  기존 해시 없는 `accept`는 최근 제출본에 대한 확인으로 유지한다.
  [개별 사례 수용](role-feedback.md#다음-작업에서-우선-확인할-항목)·침묵·테스트 성공·푸시로 전체 수용을 추정하지 않는다.
  확정된 작업은 닫히며 이후 별도 요청은 새 작업으로 구분한다.
- 검사한 파일 집합과 현재 내용이 `snapshot`을 결정한다. 같은 범위의 파일을 빠뜨리지 않는다.
  누락·부분 검사·여러 묶음은 단일 제출로 기록하지 않는다. 검토 후보가 없어도 통과를 증명하지 않는다.
- 후속 요청은 `status work-01`로 기존 상태부터 확인한다. 원래 계약 위반은 `defect`, 요구 누락은
  `omission`, 이미 합의한 지적의 재발은 `recurrence`로 수정 시작 때 기록한다. 한 회차에 주된 이유 하나만 택한다.
  제출 전 자체 수정·CI 실패와 독립 검토 지적은 제외한다.
- 새 요구·기준 변경·처음 밝힌 선호는 각각 `note work-01 --reason new_requirement`,
  `criteria_change`, `preference`로 구분한다. 범위가 달라진 작업은 별도 키로 시작한다.
  원래 결과를 사용자가 확인하지 않았다면 미확인으로 둔다.
- 다른 작업이나 응답 대기로 중단하면 `pause work-01`, 재개하면 `resume work-01`을 쓴다.
  구간을 놓쳤다면 재제출용 `review`에 `--time-missing`을 붙인다. 추가 수정은 같은 키로 시작과 재제출을 반복한다.

## 해석과 보관

`backend_rework summary`로 현재 프로젝트 통계를 조회한다. 재수정률(`rework_percent`)은
확정 작업(`confirmed`) 중 한 번 이상 수정한 작업(`reworked`)의 백분율이다. 예를 들어
확정된 두 작업 중 하나만 세 번 고쳤다면 재수정률은 50%이고 수정 횟수(`correction_rounds`)는 3이다.
미확인 작업과 그중 수정에 들어간 건수도 함께 본다. 확정 건수가 없으면 비율은 `null`이다.
수정 시간은 시작부터 재제출까지 명시한 중단을 뺀 경과 시간의 작업별 합계다. 한 회차라도
시간이 빠지면 그 작업 전체를 평균·중앙값에서 빼고 누락 건수에 넣는다. 측정 대상이 없으면
시간은 `null`이다. [전체 요청 시간과 사용량](request-measurement.md)은 별도로 대조한다.
기록 누락이나 미확인 비중이 다른 집단을 비교해 효과를 단정하지 않는다.

도구는 프로젝트 절대 경로와 작업 키를 각각 해시로 저장하고, 제출 해시·분류·UTC 시각을 로컬에 보관한다.
경로나 대화 원문을 키로 쓰지 않는다. 해시만으로 키를 되찾을 수 없으므로 기존 비공개 작업 ID를
재사용한다. 직접 기록하는 기존 `submit`·`start`·`resubmit`도 유지한다. 두 방식으로 같은 사건을 중복 기록하지 않는다.
