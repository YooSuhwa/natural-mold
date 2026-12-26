# 스킬 평가를 검증하는 방법

같은 평가 세트에서 답변 평가와 실제 실행 평가를 선택할 수 있다. 답변 평가는 기존 배지와 버전별 통계를 유지한다. 실제 실행 평가는 스킬이 과제를 끝내는 데 어떤 역할을 했는지 시행별로 확인한다. 결과를 볼 때는 스킬 사용 여부, 목표 달성, 명령 종료 상태, 생성 파일을 함께 확인한다.

## 변경별 확인 경로

| 번호 | 코드 | 재현할 동작과 회귀 시험 |
| --- | --- | --- |
| 1 | [답변 전송](../../backend/app/skills/intake/paid_transport.py) · [채점](../../backend/app/skills/intake/evaluation.py) | 이전에 승인한 답변은 저장된 버전의 지침과 채점 방식을 따른다. [버전별 회귀](../../backend/tests/skill_intake/test_evaluation_revisions.py)에서 이전 입력과 새 사유 형식을 구분한다. |
| 2 | [마이그레이션](../../backend/alembic/versions/s02_skill_evaluation_trials.py) · [상세 조회](../../backend/app/skills/intake/evaluation_trials.py) | 기존 행은 답변으로 남는다. [소유권 이전](../../backend/tests/integration/test_skill_evaluation_transfer_pg.py)과 [워커의 조직 범위](../../backend/tests/integration/test_skill_evaluation_worker_scope_pg.py)를 PostgreSQL에서 확인한다. |
| 3 | [관찰값](../../backend/app/skills/intake/agent_evidence.py) · [규칙 채점](../../backend/app/skills/intake/rule_grader.py) | 명령 실행과 성공을 따로 기록한다. [저장·조회 경계](../../backend/tests/skill_intake/test_agent_record_storage_api.py)는 마스킹 뒤 524,288바이트와 1바이트 초과, 안전 판정이 있는 경우를 비교한다. |
| 4 | [작업 그래프](../../backend/app/agent_runtime/skill_evaluation_agent.py) · [시행 자료](../../backend/app/skills/intake/agent_materials.py) | 두 군은 같은 입력을 쓴다. [자료 구분](../../backend/tests/skill_intake/test_agent_material_visibility.py)에서 작업 모델의 요청, 파일, 도구 응답, 기록을 비교하고 [격리 재생](../../backend/tests/skill_intake/agent_replay_checks.py)으로 명령과 정리를 확인한다. |
| 5 | [견적](../../backend/app/skills/intake/agent_quote.py) · [선예약](../../backend/app/skills/intake/agent_budget.py) · [복구](../../backend/app/skills/intake/agent_recovery.py) | [접수 조건](../../backend/tests/skill_intake/test_agent_admission.py), [독립 대기열](../../backend/tests/integration/test_skill_evaluation_queue_pg.py)과 [소유권 인계](../../backend/tests/integration/test_skill_agent_recovery_pg.py)를 확인한다. |
| 6 | [편집기](../../frontend/src/components/skill/skill-case-editor.tsx) · [견적 확인](../../frontend/src/components/skill/skill-evaluation-estimate-dialog.tsx) · [실행 결과](../../frontend/src/components/skill/skill-agent-evaluation-detail.tsx) | [동의 중 변경](../../frontend/src/components/skill/__tests__/skill-evaluation-consent-lifetime.test.tsx)과 [실제 앱의 두 여정](../../.agents/skills/verify-moldy/features/skill-evaluation.md)을 확인한다. |
| 7 | [연결 선택](../../backend/app/skills/intake/evaluation_routes.py) · [전송](../../backend/app/skills/intake/evaluation_send.py) | [장부 대조](../../backend/tests/skill_intake/test_agent_payments.py)에서 같은 모델과 서로 다른 모델, 직접 연결, LiteLLM과 공통 전송 대역을 구분한다. |

## 견적과 결과를 읽는 기준

- 화면의 사례 번호는 1부터 시작한다. API에서 `case_indexes=[2,7]`을 보내면 화면의 세 번째와 여덟 번째 사례다. 선택한 순서와 관계없이 의견은 원래 사례에 붙는다.
- 스킬을 사용해야 하는 사례는 비교를 켜면 두 번 시행한다. 스킬을 쓰지 말아야 하는 사례는 스킬을 사용할 수 있는 조건에서 한 번만 시행한다. 후자는 스킬을 사용했는지가 판정 기준이다.
- 전체 시행 수를 T, 별도 목표 채점이 필요한 시행 수를 G라고 하면 최대 호출은 `10T + 2G`다. 모델이 같아도 실행과 채점의 예약을 구분한다. 정상 종료한 채점 응답의 형식이 깨졌을 때만 두 번째 채점 자리를 사용한다.
- 견적 발급 후 15분 안에 동의와 첫 예약을 마친다. 최대 실행 시간은 시작부터 3,600초다. 시행별 제한은 600초와 전체 한도를 시행 수로 나눈 값 중 작은 값이다. 설정에서 더 짧은 한도를 지정할 수 있다.
- 비용·외부 전송·격리 명령 실행은 각각 동의를 받는다. 설치 승인으로 이 동의가 채워지지 않는다. 세트를 바꾸거나 견적을 다시 받을 때 동의 상태가 초기화되는지 확인한다.
- 요금이 확정된 전송은 응답 해석에 실패해도 정산한다. 미전송이 확인된 경우와 비용을 확인할 수 없는 경우를 구분한다. 전송 여부가 불확실하면 같은 요청을 다시 보내지 않는다.
- 실행의 성패와 측정 가능 여부를 구분한다. 예를 들어 명령이 실패했는데 표준 출력에 성공 문구가 있어도 성공으로 판정하지 않는다. 채점에 필요한 관찰이 없으면 측정에서 제외한다. 이미 확인한 안전 위반은 채점 형식 오류 때문에 사라지지 않는다.

## 설정과 기존 데이터

전체 평가는 `SKILL_EVALUATION_ENABLED`를 따른다. 회사별 실제 실행 설정은 `Tenant.settings.skill_agent_evaluation` 아래에 허용 여부와 변경 번호를 저장한다. 키를 생략하면 기본으로 허용한다. 명시한 제한, 사용자와 조직의 설정, 긴급 중지, 스크립트 제한과 필수 승인 조건이 우선이다. 회사 설정이 손상되면 실제 실행을 중단한다. 회사 설정을 변경해도 기존 반입 정책의 버전과 설치 지문은 유지한다.

두 평가의 대기열을 분리했다. [워커 중단 시험](../../backend/tests/integration/test_agent_evaluation_handoff_pg.py)은 허가 커밋 직전과 직후, 전송 뒤 응답 전, 응답 뒤 정산 전의 네 시점에서 기존 워커를 종료한다. 기존 작업이 만료되거나 중단되면 전송과 정산 기록을 먼저 대조한다. 리더가 교체돼도 다른 워커가 소유한 실행을 정리하지 않는다. 재실행은 새 견적과 동의로 시작한다.

보관 기간이 지나면 점수와 합계를 유지하고 민감한 상세는 제거한다. 버전 1의 답변 의견은 기존 보관 규칙을 따른다. 버전 2의 채점 사유는 30일이 지나면 더 이상 제공하지 않는다. 원래 조직에 속한 시행 기록은 다른 조직으로 넘기지 않는다. 이전 스키마로 돌아가려면 새 접수를 닫고 워커를 비운다. 실제 실행 이력이나 시행, 정리 대기 행이 남아 있으면 내리기를 거절한다. 이때는 데이터를 유지하고 실제 실행 설정을 끈다.

## 격리 검증

이 저장소의 [로컬 개발 안내](../../README_KO.md)와 [이미지 준비 절차](../e2e-coverage.md#images)를 따른다. 로컬 개발 서버와 공유 DB를 사용하지 않는다. 아래 명령은 저장소 루트에서 한 묶음씩 실행한다.

```bash
export MOLDY_DISABLE_ENV_FILE=true PYTHON_DOTENV_DISABLED=1
bun run check
bun run check:full
(
  cd backend
  uv run --frozen alembic heads
  uv run --frozen python -I -S -B app/skills/intake/grader_child.py verify
  bash ../scripts/with-test-sandbox.sh uv run --frozen --extra dev python -m pytest -q tests/skill_intake/agent_replay_checks.py tests/external/test_live_evaluation_sandbox.py
)
bash scripts/run-isolated-postgres-tests.sh paths \
  tests/integration/test_agent_admission_pg.py \
  tests/integration/test_skill_agent_policy_pg.py \
  tests/integration/test_skill_evaluation_transfer_pg.py \
  tests/integration/test_skill_evaluation_worker_scope_pg.py \
  tests/integration/test_skill_evaluation_queue_pg.py \
  tests/integration/test_skill_agent_recovery_pg.py \
  tests/integration/test_agent_evaluation_handoff_pg.py \
  tests/integration/test_agent_evaluation_revocation_pg.py
bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh
E2E_FIXTURE_LOCALE=en bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh
```

브라우저 여정은 로컬 모델 대역과 격리한 PostgreSQL, 실제 API·워커와 OpenSandbox를 사용한다. 설치부터 견적·동의·실행·새로고침·의견·취소까지의 결과와 편집 충돌 복구를 별도로 남긴다. 이 과정의 청구액은 합성 값이다. 실제 모델의 응답이나 계정은 CI의 통과 조건에 포함하지 않는다.

공통 게이트웨이 연동 전에는 기존 직접 연결과 설정한 LiteLLM 경로를 사용한다. 게이트웨이 전환을 위한 호출 계약은 대역으로 시험한다. 경로가 바뀌어도 기존 견적에 기록된 전송 방법과 역할별 모델·단가는 유지한다.
