# 명시적 로컬 경험 평가와 불변 기록

`scripts/workflow_experience.py`는 표준 라이브러리만 사용하는 선택적 helper다. 반복 문제의
작은 변경을 동일 완료 기준으로 비교한 관측을 보존한다. 작은 일상 작업에는 요구하지 않는다.
기존 결과·검사·비교 요약을 재사용하고 원본 세션이나 테스트를 기본으로 다시 읽거나 실행하지
않는다. `feedback_exchange`의 PC 간 허용된 요약 스키마는 변경하지 않는다.

`assess(data, *, root, project, allowed_files)`는 읽기 전용 dict API다.
`record(data, *, output, root, project, allowed_files)`는 다시 평가한 결과를 `O_EXCL`,
소유자 `0600`으로 한 번 생성한다. 기존 파일 수정·삭제·업그레이드는 없다. 쓰기 실패의
불완전 파일도 덮어쓰지 않는다. 호출자가 진단하고 새 이름을 선택한다. import/help는 IO가 없다.

```sh
python3 scripts/workflow_experience.py assess --input /example/private/input.json \
  --root /example/ai-workflow --project /example/product --allow /example/private/summary.json
python3 scripts/workflow_experience.py record --input /example/private/input.json \
  --root /example/ai-workflow --project /example/product --allow /example/private/summary.json \
  --output /example/private/experience-001.json
```

경로는 가상이다. 입력·근거·출력은 checkout/project 밖 기존 소유자 `0700` 폴더에 두고
입력·근거는 소유자 `0600` 단일 링크 일반 파일로 준비한다. 절대 canonical 경로만 허용하며
symlink와 `..`를 거절한다. `--allow`는 정확한 요약 파일별로 반복한다. 디렉터리 스캔이나
payload 안 경로의 추적은 없다. stdout도 비공개다. 같은 사용자의 악의적인 부모 경로 교체를
완전히 방어하는 보안 경계는 아니며 읽기는 파일별 시점이다.

v1 입력은 다음 키가 모두 필요하고 추가 키는 거절한다. 아래 하위 구조도 엄격하다.

| 키 | 계약 |
| --- | --- |
| schema / authorized | 정수 1 / 명시 true: 호출자 권한 선언 |
| domain / task_type / change / applicability / limitations | 각각 비어 있지 않은 최대 512자 문자열 |
| outcome | helped / hurt / no_effect / inconclusive: 호출자 선언 |
| claim | qualitative / time_ms / tokens |
| confounded | boolean: 알려진 조건 차이·혼입이면 true |
| evidence | quality / conditions / source / baseline / candidate 다섯 키, 각각 null 또는 참조 |

참조는 `{"path":"/example/private/summary.json","sha256":"<실제 64자리 소문자 SHA256>",
"pointer":"/quality"}`다. 파일 전체 해시와 선택 JSON pointer가 필요하다. 빈 pointer와
동일 path/pointer 중복은 거절한다. 다른 참조라는 이유로 독립 관측임을 인증하지 않는다.
선택 payload는 기록에 복사하지 않고 참조만 보존한다. 아래는 선택 값의 가상 예시다.

```json
{
  "quality": {"status":"pass", "reviewer":"independent"},
  "conditions": {"verified":true},
  "source": {"verified":true},
  "baseline": {"id":"fictional-a", "completion":"AC1", "scope":"whole task", "outcome":"pass", "time_ms":null, "tokens":100},
  "candidate": {"id":"fictional-b", "completion":"AC1", "scope":"whole task", "outcome":"pass", "time_ms":null, "tokens":80}
}
```

quality.status는 pass/fail/unknown, reviewer는 self/independent/user/unknown이다.
conditions/source의 verified는 boolean이다. 관측 id/completion/scope는 null 또는 최대
512자 문자열, outcome은 pass/fail/unknown, time_ms/tokens는 null 또는 0..2^53−1 정수다.
실제 측정값만 사용하고 미측정은 null로 보존한다. bytes를 tokens로 환산하지 않는다.
기존 [비교 계약](routing-comparison.md)의 동일 완료 기준·명시 범위·품질·중복 없는 측정
원칙을 사용한다. 캐시/추론 세부값을 합계에 다시 더하거나 부분 측정을 전체로 선언하지 않는다.
원천 측정 검증은 기존 측정 도구가 담당하며 이 helper는 인증하지 않는다.

반환 v1은 `declaration`에 입력을 보존한다. `evidence_complete`는 다섯 근거 존재,
independent/user의 pass 품질, 조건·출처 verified, 서로 다른 관측 ID·같은 비어 있지 않은
completion/scope·알려진 결과를 검사한다. 수치 claim이면 양쪽 해당 counter도 필요하다.
`positive_candidate_eligible`은 추가로 helped, confounded=false, candidate pass와
수치 claim의 감소 및 baseline pass를 요구한다. 수치 개선은 공통 완료·품질 기준을 성공한
baseline과 candidate를 비교해야 한다. 실패·미확인 baseline에는 고정 사유
`baseline_not_passed`를 추가해 수치 후보 승격을 막는다. 알려진 실패 baseline의 근거 완전성과
산술 차이는 보존할 수 있지만 수치 절감으로 해석하지 않는다. 정성적(qualitative) 실패→성공은
별도로 후보 평가할 수 있으며 이때 수치 차이는 null이다. confounded나 hurt/no_effect/inconclusive도 기록 가능하며
완전성과 후보 자격은 분리한다. 실패한 candidate도 보존하되 후보로 승격하지 않는다.
`reasons`는 미충족 고정 코드 목록, `candidate_minus_baseline`은 비교 가능한 수치 claim의
산술 차 또는 null이다. filled fields와 산술 차이는 인과적 절감 인증이 아니다.
`authenticity=caller_declared_not_authenticated`, `causality=not_established`,
`automation_allowed=false`를 항상 반환한다. 실제 원천 진위·권한·독립성·조건 일치의 의미와
인과성은 JSON helper 밖에서 검토한다. 후보는 자동 채택이나 일반화된 개선이 아니다.

입력 32KiB, 근거 최대 5파일×64KiB, JSON 깊이 12(중복 키/NaN 거절), 출력 48KiB다.
경로 1024자, pointer 256자, 근거 슬롯 5개다. 초과는 자르지 않고 거절한다.
API 오류는 `ExperienceError` 고정 코드다. CLI 성공은 JSON/exit 0, 오류는
`{"error":"고정 코드"}`/exit 2이며 stderr에 private 경로·값·traceback을 노출하지 않는다.
코드: invalid_arguments, invalid_input, unsafe_path, evidence_not_allowed,
duplicate_evidence, evidence_changed, invalid_evidence_pointer, size_limit,
invalid_private_input, record_exists, record_failed. IO/JSON 내부 오류는
invalid_private_input으로 고정하며 생성 IO 실패는 record_failed다. 부분 파일이 남을 수 있다.

정책·역할·Controller·Entry·guard·hook·trace·DB를 변경하지 않는다. daemon, 자동 검색/회수,
prompt 주입, 전역 학습, 채택, 모델·에이전트 실행은 없다. 향후 조건부 회수는 별도 작업이다.
합성/CLI 검사는 실제 효과나 앱 전체 자동화 증명이 아니다. 실제 사례 채택·native 종료/Stop/
usage/SQLite replay·정책 복원은 독립 검토 후 담당 조율자가 확인한다.
