# 역할별 수정 사례 재사용

[공통 피드백 원칙](../principles/change-quality.md#기준-사례와-수정-피드백)에 따라 사용자 지적,
수정 전후 산출물과 다음 제출에서 확인할 질문을 연결한다. 프로젝트와 역할이 일치하는 사례를
첫 작성·제출 점검에 사용하며, 검증자는 대상 작성 역할의 기준도 함께 조회한다.

## 비공개 도구가 연결된 checkout

공통 checkout의 `.ai-role-feedback.local.md`에 개인 도구가 명시 연결돼 있을 때만 사용한다.
없으면 현재 요구와 프로젝트 지침으로 진행한다. 개인 기록과 도구는 공개 checkout에 포함하지 않는다.

```sh
python3 -B "$WORKFLOW_ROOT/local/role-feedback/feedback.py" examples "$PROJECT_ROOT" --role frontend
python3 -B "$WORKFLOW_ROOT/local/role-feedback/feedback.py" examples "$PROJECT_ROOT" "$KEY" --role frontend
```

지원 역할은 backend, frontend, architect, designer, verifier, coordinator, office-author,
technical-writer다. 역할을 생략하면 기존 backend 조회를 유지한다. 같은 주제 키도 역할별로
구분하며 `all`은 사례 저장 대상으로 사용하지 않는다.

이미 출처를 검토한 프로젝트 선호가 있을 때 `record-example "$PROJECT_ROOT" "$KEY" --role ROLE`의
표준입력으로 현재 선호 버전, `reviewed: true`, 수정 전 전체 Git 커밋, 같은 파일 경로,
수정 전후 SHA-256과 짧은 `before/after/check`를 제공한다. 개인 도구의 EXAMPLES.md에서
입력 형식을 확인한다. 새 선호나 사용자 수용을 자동 생성하지 않는다.

- 기존 Java·Python backend 사례는 구문 검사와 파일 해시를 대조한다.
- 다른 산출물은 [파일 대조](../scripts/feedback_examples.py)로 정확한 Git 기준과 작업 파일의
  해시를 확인한다. 파일별 1 MiB 이내의 명시 파일 하나만 읽고 원문은 상태에 저장하지 않는다.
  문서·화면·설계·검증 자료에 사용할 수 있지만 형식이나 내용의 품질을 검사하는 기능은 아니다.
- 변경 전 파일이 Git에 없거나 이름이 바뀌었거나 기준이 불명확하면 이 경로로 등록하지 않는다.
  사용자 지적과 실제 변경의 관련성, 중요한 예외와 역할별 기능·렌더·계산 검사는 담당자가 확인한다.
- 같은 수정이나 동일 사례는 중복 저장하지 않는다. 선호가 철회·변경되면 이전 사례를 재사용하지
  않는다. 같은 방향의 새 근거는 기존 사례와 연결한다. 전체 수정본 수용은 별도로 확인한다.

## 다음 작업에서 우선 확인할 항목

등록 후 `brief "$PROJECT_ROOT" ROLE`에서 해당 역할의 최신 사례와 질문을 대조한다.
`repeated: true`는 같은 방향의 서로 다른 요청이나 검토한 수정 사례가 여러 개라는 뜻이다.
첫 산출물에서 해당 조건과 보존할 예외를 먼저 대조하고 제출 전 같은 질문을 다시 확인한다.
지적이 반복됐다는 사실만으로 원래 계약 위반을 확정하지 않는다.

개인 도구의 `record-outcome`은 사용자가 **특정 수정본**에 대해 명시한 결과만 기록한다.
해당 프로젝트·역할·주제의 `examples`에서 현재 선호 버전과 대상 변경 및 수정본 해시를 대조한다.
입력 형식은 연결된 개인 도구의 EXAMPLES.md를 따른다. 과거 버전에 대한 답은 그 버전에만 남긴다.

| 최신 사례의 `outcome` | 준비 단계의 처리 |
| --- | --- |
| 없음 | 요청한 방향만 참고한다. 수용 여부는 미확인이다. |
| `accepted` | 해당 수정본의 전후 사례와 확인 질문을 함께 본다. |
| `defect` · `omission` · `recurrence` | 각각 결함·기존 요구 누락·합의한 지적의 재발이다. 선호와 사유만 남기고 재수정을 요청받은 예시는 추천하지 않는다. |

새 요청·기준 변경·처음 밝힌 취향은 위 재수정 사유에서 제외한다. 개별 산출물의 결과는
[백엔드 작업 전체의 수용](backend-rework.md#중단과-수용)과 별도로 관리한다.
화면 폭·시트 수·문구 같은 개별 선택은 그 목적과 범위에 남긴다. 검토 통과를 사용자 수용이나
다른 프로젝트 적용 근거로 바꾸지 않는다. 자동 대화 수집·범위 확대·다른 대화 전달을 추가하지 않는다.
