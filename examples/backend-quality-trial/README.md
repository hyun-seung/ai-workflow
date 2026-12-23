# 백엔드 품질 기준 과제

역할·지침을 읽은 사실과 실제 코드 결과를 구분하기 위한 작은 시범 묶음이다.
[cases.json](cases.json)은 공개 하네스 Python 코드의 기존 회귀 여섯 개를 재사용하고,
공유 파일 충돌의 생성 입력을 inode 기준과 대조하는 속성 검사 하나를 연결한다.
현재 Java·Spring 제품 코드의 가독성이나 사용자 재수정 감소를 검증한 자료는 아니다.
새 모델·에이전트·의존성을 실행하거나 점수로 자동 승인하는 도구도 추가하지 않는다.

저장소 루트에서 기준 동작만 확인하려면 다음을 실행한다. 테스트의 기존 임시 fixture만 쓰고
native 호출은 임시 실패 실행 파일로 차단한다. 이 명령은 후보 작성·가독성 판단을 수행하지 않는다.

```sh
PYTHONPATH=scripts:tests python3 - <<'PY'
import json
import os
from pathlib import Path
import tempfile
import unittest

cases = json.loads(Path('examples/backend-quality-trial/cases.json').read_text())['cases']
with tempfile.TemporaryDirectory() as directory:
    cli = Path(directory) / 'forbidden-native-cli'
    cli.write_text('#!/usr/bin/env python3\nraise SystemExit("Native execution forbidden")\n')
    cli.chmod(0o700)
    os.environ['ORCA_CLI_COMMAND'] = str(cli)
    names = [case['behavior_test'] for case in cases]
    names += [case['property_test'] for case in cases if 'property_test' in case]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(not result.wasSuccessful())
PY
```

## Java 읽기 예시

가상의 신청 처리에서 권한 거절이 중복 확인보다 우선한다. 중복 신청은 그대로 돌려주고,
신규 신청은 정원에 따라 상태를 정한 뒤 한 번 저장한다. 첫 구현에서 이 순서가 보이는지
[조건문 기준](../../runtime/backend-quality.md#조건문-및-조기-반환)과 대조한다.

정리 전에는 신규 처리 전체가 두 단계 안에 들어간다.

```java
Status register() {
    if (!canRegister()) {
        throw new SecurityException();
    } else {
        if (alreadyRegistered()) {
            return Status.DUPLICATE;
        } else {
            Status status;
            if (hasVacancy()) {
                status = Status.CONFIRMED;
            } else {
                status = Status.WAITLISTED;
            }
            save(status);
            return status;
        }
    }
}
```

정리 후에는 거절과 중복을 먼저 끝낸다. 두 상태 모두 저장해야 하므로 마지막 `else`는 유지한다.

```java
Status register() {
    if (!canRegister()) {
        throw new SecurityException();
    }
    if (alreadyRegistered()) {
        return Status.DUPLICATE;
    }

    Status status;
    if (hasVacancy()) {
        status = Status.CONFIRMED;
    } else {
        status = Status.WAITLISTED;
    }
    save(status);
    return status;
}
```

권한이 없고 중복인 경우 중복 여부를 조회하지 않는지, 중복이면 정원 조회와 저장을 모두
건너뛰는지, 신규 두 경로에서 저장값과 반환값이 일치하는지 확인한다. 응답 JSON 필드명만
바뀔 때 이 메서드까지 바뀐다면 전송 형식과 업무 판단의 경계를 다시 본다. 이 예시는
분기와 책임을 비교하는 용도이며 실제 정원 경쟁이나 DB 원자성은 별도 검증이 필요하다.

## 준비와 실행

1. cases의 필요한 과제를 고르고 원래 요청·프로젝트 규칙·기준 snapshot·검증 명령을 고정한다.
   `target_files`는 영향 확인의 시작점이며 변경 허용 목록이나 전체 완료 범위가 아니다.
2. 후보를 작성하기 전에 `behavior_test`로 기존 동작을 확인한다. `tests`와 `scripts`를
   PYTHONPATH에 두고 unittest의 정확한 method를 실행한다. 실제 native 실행은 금지된
   임시 `ORCA_CLI_COMMAND`로 막고 테스트의 기존 fake/mock만 사용한다.
3. 현재 승인된 개발 과제나 격리된 복제본에서 `task`와 공통 품질 기준으로 작은 변경을 만든다.
   기대 답안을 프롬프트에 넣거나 기능·인터페이스·설정·주변 정리를 범위 밖으로 늘리지 않는다.
   사례를 시험한다는 이유로 실제 정책·원장·사용자 DB를 변경하지 않는다.
4. 같은 검사를 후보에 실행하고 진입점부터 실제 diff를 읽어 아래 차원을 각각 판정한다.
   테스트 통과만으로 가독성이나 전체 요구 충족을 통과시키지 않는다. 기존 독립 검토가 필요하면
   그 검토자가 확인하며, 같은 AI의 자체 평가는 독립·블라인드 평가로 기록하지 않는다.

`behavior_test`는 동작 보존 근거 하나다. 새 경로·의존성·실패 조건에 추가 검사가 필요하면
변경 영향에 맞춰 수행한다. 원래 재현이나 격리된 결함 주입으로 검사의 결함 탐지력을 확인할
때도 정상 작업공간을 바꾸지 않고 원래 실패와 수정 후 결과를 구분한다.

## 판정과 비교

기존 [역할 스킬 기록](../../templates/role-skill-review.md)에 다음 차원의
`pass / fail / unverified`와 위치·근거를 짧게 통합한다.

- **계약 보존:** 실제 입력·출력·오류·저장·권한·복구 조건을 지키는가?
- **읽기 흐름:** 업무 단계·이름·책임과 중요한 실패 조건이 코드에서 보이는가?
- **구조의 필요성:** 현재 문제에 필요 없는 전달 층·인터페이스·설정·의존성을 늘렸는가?
- **검증의 적합성:** 검사가 실패 조건을 실제로 잡고 주장한 범위와 일치하는가?

계약·필수 규칙 위반은 수정한다. 선택적 문체·패턴을 결함으로 점수화하거나 줄 수·분기 수·
평균 점수로 필수 실패를 상쇄하지 않는다. 가독성 판정과 사용자 확인은 자동 단언과 구분한다.

지침 효과 비교는 같은 완료 기준과 입력·snapshot·모델/effort·검사 조건을 유지하고, 평가용
변형 입력은 기준 예시와 구분한다. 후보 작성·검사·검토·수정·대기의 실제 시간과 공식 사용량,
후속 수정의 이유를 기록한다. 미측정은 null이며 새 요구와 반복 결함 수정을 분리한다.
여섯 과제는 초기 진단용이고 일반 정확도·Java 호환성·절감률의 통계적 근거가 아니다.
파일 충돌 속성 검사는 고정 seed의 유한 입력·regular file·hardlink에 한정한다. 디렉터리,
없는 경로·권한 오류·경쟁 시점은 기존 별도 검사 범위이며 모든 파일시스템의 안전성 증명이 아니다.

cases의 `agent_evaluation_status`는 실제 후보 실행 결과가 아니다. 기준 테스트를 실행해도
자동 변경하지 않으며, source/patch·로그·판정·사용량을 비공개 실행 기록에 따로 남긴다.
실제 AI 과제를 돌리지 않았다면 기준 실행만 보고한다. [행동 관측 검사](../../runtime/behavior-evaluation.md)는
별도 계약이며 이 묶음의 코드 품질을 인증하지 않는다.
