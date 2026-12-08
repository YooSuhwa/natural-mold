# ADR-037 스킬 스튜디오의 편집과 평가

현재 스킬 스튜디오와 평가 워커에서 구현한 동작을 기록한다.

## 스튜디오 링크와 세션 재진입

스튜디오는 현재 경로로 탭을 정한다. 공통 레이아웃에서 하위 경로의 스킬을 알 수 없는 빌더 화면은 세션의 개선 원본, 완성된 스킬 순으로 대상을 찾고, 세션 없는 빌더 인덱스는 쿼리의 스킬 ID를 사용한다. 과거 상세 링크도 단일 경로 세그먼트로 쓸 수 있는 ID면 서버에서 해당 탭으로 보낸다. 해석할 수 없는 링크에서는 목록을 연다.

스킬 빌더는 사용자별 내부 에이전트의 대화로 실행하며 일반 대화 목록에서는 숨긴다. 대화를 삭제해도 세션은 남는다. 저장된 세션을 다시 열 수 있도록 예전 단계 값도 읽고, 한 대화에 과거 세션이 여러 건 연결됐다면 접근 가능한 가장 최근 세션을 찾는다.

세션 생성 응답을 기다리는 동안 사용자가 다른 화면으로 이동했다면 강제로 되돌리지 않는다. 새 세션은 목록에서 다시 열 수 있다. 처음 입력한 요청은 활성 세션에 메시지와 실행 이력이 없고 현재 스레드도 비어 있을 때 한 번만 보낸다. 새로고침만으로 완료되거나 중단된 작업을 다시 시작하지 않기 위해서다.

[skill-studio-shell.tsx](../../frontend/src/app/skills/_components/skill-studio-shell.tsx) · [page.tsx](../../frontend/src/app/skills/page.tsx) · [skill_builder_run_access.py](../../backend/app/services/skill_builder_run_access.py) · [skill_builder_session.py](../../backend/app/models/skill_builder_session.py) · [skill-builder-auto-request.test.tsx](../../frontend/src/app/skills/builder/%5BsessionId%5D/_components/__tests__/skill-builder-auto-request.test.tsx)

## 드래프트 재개와 최종 저장

시험 실행은 세션 단위로 승인할 수 있고 최종 저장은 매번 확인한다. 반복 시험에 동의해도 스킬 게시는 사용자가 결정한다. 빌더 대화에서 게시할 때는 디스크의 바이너리 자산까지 검사하고 시험 입력은 패키지에서 제외한다. REST 확인 경로는 호출자가 보낸 초안을 게시한다.

저장을 시작하면 확인 중 상태를 먼저 커밋해 중복 게시를 막는다. 실패나 취소로 끝나면 상태를 풀어 같은 세션에서 다시 시도할 수 있다. 기존 스킬을 개선한 경우에는 원본을 잠근 뒤 세션 시작 때의 해시와 비교한다. 그사이 원본이 바뀌었다면 충돌로 반환해 다른 편집을 보존한다.

대화가 남아 있는 초안은 장기 미사용 기한까지 재개할 수 있다. 기한을 0 이하로 설정하면 유휴 상태만으로는 폐기하지 않는다. 연결된 대화가 없거나 설정한 기한을 지난 세션은 먼저 폐기 상태로 바꾸고 별도 보존 기간이 지난 뒤 파일을 회수한다.

[skill-builder-chat.spec.ts](../../frontend/e2e/skill-builder-chat.spec.ts) · [skill_builder_confirmation.py](../../backend/app/services/skill_builder_confirmation.py) · [skill_builder_finalize.py](../../backend/app/services/skill_builder_finalize.py) · [skill_draft_workspace.py](../../backend/app/services/skill_draft_workspace.py)

## 선택한 스킬의 삭제 확인

삭제를 확인할 때는 선택 당시의 객체 대신 선택한 ID와 표에 전달된 최신 목록으로 대상을 다시 계산한다. 새로 읽은 목록에서 대상이 모두 사라지면 확인을 닫고 선택도 비운다. 나중에 같은 스킬이 다시 보인다는 이유만으로 삭제 확인이 열려서는 안 된다. 연결 수가 있는 스킬을 삭제할 때만 에이전트 목록에서 영향을 받는 이름을 찾고, 이름 조회에 실패하면 확인 창에 표시한다.

일괄 삭제는 단건 삭제를 순차 요청한다. 이미 삭제된 스킬은 요청한 결과에 도달했으므로 성공으로 세고, 일부 요청이 실패하면 해당 스킬 이름을 알려 준다.

[skill-list-table.tsx](../../frontend/src/app/skills/_components/skill-list-table.tsx)

## 편집 중인 본문과 버전 비교

서버에서 읽은 본문이 갱신되면 편집기의 값이 마지막으로 받은 본문과 같을 때만 새 값으로 바꾼다. 이렇게 하면 롤백 결과를 바로 보여 주면서 저장하지 않은 편집도 보존할 수 있다.

비교 기준은 리비전 상세의 부모 ID로 정한다. 첫 리비전은 빈 원본과 비교하고, 부모는 있지만 스냅샷을 회수한 경우에는 비교할 수 없다고 표시한다. 회수된 부모를 빈 파일로 보면 전체 본문이 추가된 것처럼 보인다. 줄 끝을 정규화해 동일성을 먼저 확인하며 빈 파일과 한 줄이 비어 있는 파일은 구별한다. 실제 차이가 있을 때만 계산량과 표시 줄 수를 제한한다.

[skill-detail-text-editor.tsx](../../frontend/src/components/skill/skill-detail-text-editor.tsx) · [skill-revision-diff-card.tsx](../../frontend/src/components/skill/skill-revision-diff-card.tsx) · [skill-revision-diff-lines.test.ts](../../frontend/src/components/skill/__tests__/skill-revision-diff-lines.test.ts)

## 스킬 평가의 비교 기준과 비용

스킬 평가의 사전 예상치는 선택한 비교 조건과 같은 입력으로 계산한다. 객체 입력도 실제 프롬프트처럼 유니코드 문자를 보존한 JSON으로 환산한다. 사용자가 비교군을 바꾸면 예상치를 다시 요청하고 최신 요청의 결과만 표시한다. 비교군을 끈 경우에는 스킬 실행과 채점만 호출 수에 포함하며 대조 점수, 통과율, 차이는 비워 둔다.

실행 결과에서는 추정치와 실측치를 구분한다. 호출했으나 사용량을 받지 못했다면 토큰은 미측정이며 비용도 알 수 없다. 토큰을 받았더라도 단가가 없으면 비용을 합산하지 않는다. 사람이 남긴 만족도와 의견은 실측 통과율과 별도로 보관한다. 에이전트의 스킬 사용 건수는 해당 도구가 성공한 경우만 늘리고, 평가 실행과 빌더의 시험 실행은 이 수치에서 제외한다.

[skill_evaluation_service.py](../../backend/app/services/skill_evaluation_service.py) · [skill_evaluation_usage.py](../../backend/app/services/skill_evaluation_usage.py) · [skill-evaluation-set-card.tsx](../../frontend/src/components/skill/skill-evaluation-set-card.tsx) · [skill-feedback-card.tsx](../../frontend/src/components/skill/skill-feedback-card.tsx) · [skill_executor.py](../../backend/app/agent_runtime/skill_executor.py)

## 평가 사례 채점과 결과 보존

각 채점 결과를 입력 순번에 연결해 한 사례의 오류가 다른 사례의 결과를 바꾸지 않게 한다. 채점 응답이 통과나 실패를 명시하지 않으면 유효한 점수로 판정하고, 점수도 판별할 수 없으면 실패로 센다. 이 판정을 먼저 확정해 사례 목록과 요약, 비교 통계의 통과율이 일치하게 한다.

평가 워커는 전용 PostgreSQL 연결의 세션 잠금으로 리더를 정한다. 잠금을 얻은 트랜잭션은 바로 끝내고, 내려갈 때는 진행 중인 작업을 정리한 뒤 잠금을 푼다. 해제 여부가 불확실한 연결은 풀에 돌려보내지 않는다. 실행 기한은 사례 수와 비교군에 따른 예상 호출 수로 정하되 하한과 상한을 둔다. 정상적인 다건 평가에 충분한 시간을 주면서 응답 없는 호출을 무한정 기다리지 않기 위해서다.

결과와 측정 사용량을 먼저 커밋하고 스킬 사용 원장은 별도 세션에서 기록한다. 원장을 쓰는 도중에 취소되더라도 이미 완료된 평가가 사라지지 않는다.

[skill_evaluation_llm.py](../../backend/app/services/skill_evaluation_llm.py) · [skill_evaluation_worker.py](../../backend/app/services/skill_evaluation_worker.py) · [skill_evaluation_worker_leader.py](../../backend/app/services/skill_evaluation_worker_leader.py) · [test_skill_evaluation_service.py](../../backend/tests/test_skill_evaluation_service.py)

## 평가 세트 가져오기와 자동 준비

외부 평가 파일을 읽을 때는 사례 메타데이터를 보존하고 실행 명령은 제외한다. 가져온 파일이 사용할 명령을 바꾸지 못하게 하기 위해서다. 스킬 업로드나 설치 때 평가 세트를 자동으로 준비하는 작업은 세이브포인트 안에서 수행한다. 평가 세트 생성에 실패해도 사용자가 요청한 스킬 저장은 완료할 수 있다.

[skill_evaluation_auto_preparation.py](../../backend/app/services/skill_evaluation_auto_preparation.py) · [test_skill_evaluation_file_adapter.py](../../backend/tests/test_skill_evaluation_file_adapter.py)

## 드래프트 상태 표시

빌더에서 파일이나 검증 결과가 갱신되면 최신 실행의 정보를 표시하고, 첫 진입처럼 실행 정보가 없을 때는 저장된 세션 상태를 읽는다. 검증 항목은 실제 검증기의 이슈 코드에서 구성하고 분류하지 못한 코드도 기타 검사로 보여 준다. 새 검사가 추가된 뒤 오류가 상세에만 남고 요약에서는 사라지는 일을 막는다.

[skill-builder-rail-model.ts](../../frontend/src/app/skills/builder/%5BsessionId%5D/_components/skill-builder-rail-model.ts)

## 현재 스킬의 캐시와 버전 통계

에이전트와 스킬의 연결이 바뀌면 연결 수를 보여 주는 스킬 목록과 현재 상세를 갱신한다. 과거 리비전의 스냅샷은 내용이 고정돼 있으므로 다시 조회할 필요가 없다. 평가 폴링에서 진행 중인 실행이 모두 끝난 것을 확인하면 별도로 캐시된 버전 통계와 사용량도 갱신한다. 실행 상세만 갱신하면 방금 끝난 평가가 통계에 반영되지 않을 수 있다.

[use-agents.ts](../../frontend/src/lib/hooks/use-agents.ts) · [use-skill-evaluations.ts](../../frontend/src/lib/hooks/use-skill-evaluations.ts)
