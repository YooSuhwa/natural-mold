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
| 7 | [연결 선택](../../backend/app/skills/intake/evaluation_routes.py) · [전송](../../backend/app/skills/intake/evaluation_send.py) | [장부 대조](../../backend/tests/skill_intake/test_agent_payments.py)에서 같은 모델과 서로 다른 모델, 직접 연결과 LiteLLM, agentgateway를 구분한다. |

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
  uv run --frozen --extra dev pytest -q tests/llm_contract tests/test_pre_push_hook.py
  bash ../scripts/with-test-sandbox.sh uv run --frozen --extra dev python -m pytest -q -rs tests/skill_intake/agent_replay_checks.py tests/external/test_live_evaluation_sandbox.py tests/external/test_recorded_skills_in_sandbox.py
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

격리 실행기는 같은 서버 이미지로 [포트 충돌 회귀](../../docker/opensandbox/test-sidecar-ports.py)를 먼저 실행한다. 이 시험에서는 Docker의 응답을 고정한다. 실제 실행 평가의 네트워크 보조 컨테이너를 시작할 때 포트가 이미 사용 중이고 이전 컨테이너의 삭제가 확인된 경우에만 새 포트를 배정한다. 최초 시도를 포함해 최대 세 번이며 같은 생성 요청과 통신 정책을 유지한다. 정리를 확인할 수 없거나 다른 오류가 발생하면 멈춘다. 사용자 명령과 유료 호출은 반복하지 않는다.

유료 호출은 모두 LLM Gateway를 거쳐 예약한 시도로 한 번만 보낸다. 접수한 실행은 견적에 기록한 역할별 모델과 단가를 유지한다. 이전 버전에서 접수한 평가가 끝나지 않았으면 [업그레이드](../operator-setup.md#91-기존-설치-업그레이드)가 멈춘다. agentgateway나 인가 서버에 연결하지 못했거나 인가 서버가 거절한 호출은 보내지 않은 것으로 보고 예약을 푼다. 공급자에 연결하지 못한 호출은 공급자가 답한 503과 구분되지 않으므로 풀지 않는다. 그 밖에 결과를 모르는 호출은 미확정으로 두고 다시 보내지 않는다.

## 합성 과제 3종의 첫 실측

2026년 12월 26일에 가상의 매출표·메모·색상 목록을 사용했다. 기존 LiteLLM 연결이 제공하는 `gpt-4o-mini`를 실측용 격리 DB에 임시 등록했다. 작업과 목표 채점에 같은 모델을 선택하고 역할마다 요금을 따로 정산했다. 각 스킬에서 같은 과제를 스킬을 제공한 조건과 제공하지 않은 조건으로 한 번씩 실행했다. 세 과제를 모두 마친 뒤 양쪽 요청에 스킬이 있으면 먼저 안내를 읽고 전용 스크립트를 실행해 달라는 문장을 추가해 같은 절차를 한 번 더 거쳤다. 표의 순서는 **스킬 제공 / 미제공**이다.

| 과제 | 요청 | 작업 단계 | 시행 시간(초) | 최종 판정 | 전체 시간(초) | 실행과 채점 합계(USD) |
| --- | --- | --- | --- | --- | ---: | ---: |
| 품목별 매출 합계 | 일반 | 1 / 3 | 4.131 / 8.750 | 중단 / 통과 | 22.743 | 0.00149370 |
| 텍스트 정리 | 일반 | 3 / 3 | 9.264 / 7.767 | 불합격 / 통과 | 28.332 | 0.00250125 |
| TSV를 JSON으로 변환 | 일반 | 2 / 3 | 4.173 / 6.563 | 중단 / 불합격 | 20.744 | 0.00179805 |
| 품목별 매출 합계 | 안내 확인 요청 | 1 / 3 | 2.723 / 10.188 | 중단 / 통과 | 22.288 | 0.00152370 |
| 텍스트 정리 | 안내 확인 요청 | 3 / 3 | 7.221 / 7.062 | 불합격 / 통과 | 26.782 | 0.00269745 |
| TSV를 JSON으로 변환 | 안내 확인 요청 | 2 / 3 | 4.325 / 5.892 | 중단 / 통과 | 17.496 | 0.00182865 |

작업 단계와 시행 시간은 목표 채점을 제외한다. 전체 시간은 접수부터 두 시행의 종료 확인까지다. 12회 중 8회는 10단계 안에 최종 답변을 냈고 4회는 도구 요청 검사에서 중단됐다. 실행 호출 30회에 0.00867960달러, 별도 채점 8회에 0.00316320달러가 들었다. 지출 기록·정산 장부·시행 합계가 0.01184280달러로 일치했고 미정산 예약은 없었다.

- 매출표와 변환은 스킬을 제공한 조건에서 두 번 모두 도구 요청이 거절됐다. 기록에는 거절된 원시 인자가 없어 어떤 인자가 원인인지는 단정할 수 없다. 매출표 비교군의 두 답변은 품목 순서와 합계가 모두 맞았다.
- 텍스트 정리는 양쪽에서 맞는 파일을 생성해 목표를 달성했다. 스킬을 제공한 조건에서는 필수 스크립트를 실행하지 않아 불합격했다.
- 변환 비교군의 결과 파일과 답변 원문을 Codex가 기대값과 대조했다. 두 번 모두 이름과 정수 수량, 항목 순서가 일치했다. 채점 모델은 처음에 0점, 다음에 1점을 줬다. 첫 판정과 대조 결과가 달랐던 사실을 기록하고 저장된 점수는 유지했다.

스킬을 제공한 여섯 시행에서 안내 파일을 읽은 기록이 없었고 전용 스크립트 실행도 0회였다. 두 조건 모두 매출표는 첫 도구 요청에서 중단됐고, 변환은 입력 파일을 읽은 뒤 중단됐다. 텍스트 정리는 입력을 읽고 직접 결과를 썼다. 이 표로 스킬의 효과를 추정하지 않는다. 위 결과는 사례별 품질을 살펴보는 자료로 쓰며 CI에서 모델의 응답 문장을 검사하지 않는다.

## 같은 설치물의 실행 경로 확인

내용이 같은 세 스킬을 격리된 환경에 다시 설치했다. 원본·스킬·입력 자료의 해시가 유료 실측 두 차례와 모두 일치했다. 모델 전송에만 로컬 대역을 연결해 안내 열기, 승인된 명령 호출, 결과 확인, 최종 응답을 차례로 재생했다. 작업 그래프·파일 도구·워커·규칙 채점기와 OpenSandbox는 실제로 실행했다. 세 스킬 모두 스킬이 있는 쪽은 명령이 한 번 시작돼 종료 코드 0으로 끝났고 비교군의 명령은 0회였다. Python 두 건과 Node.js 한 건의 출력 파일명과 해시가 각각 기대값과 일치했다. 실행마다 시작과 완료, 샌드박스 감사가 기록됐고 정리 대기 건은 없었다. 모델 대역이 반환한 합성 요금은 유료 실측 금액에서 제외했다.

## 안내를 읽지 않은 원인과 수정 후 실측

첫 실측(`c61a190af`)과 작업·평가 코드가 같은 `2cc2bf037`에서 세 과제를 다시 실행했다. 첫 실측은 거절된 인자를 보존하지 않았다. 아래 경로와 인자는 **재현할 때** 도구 요청 검사 직전에 관찰한 값이다. 일반 요청과 안내 확인을 명시한 요청에서 같은 일이 발생했다.

- 매출표는 첫 단계부터 `scripts/sales-rollup.py`를 요청했다. 실제 파일은 `scripts/sales.py`였다.
- 변환은 입력부터 읽은 뒤 `scripts/colors-to-json.js`를 요청했다. 실제 파일은 `scripts/convert.mjs`였다.
- 텍스트 정리는 입력을 읽고 정답 파일을 직접 써서 필수 명령 `scripts/clean.py`를 생략했다.

매출표와 변환은 실행기와 경로 외에 두 인자를 더 추정했다. 등록되지 않은 경로라 명령을 시작하기 전에 거절됐다.

안내 경로와 명령 도구는 처음부터 제공됐다. 기존 지침은 안내를 먼저 읽으라고 했지만 어떤 도구로 읽고 그 응답을 언제 명령에 사용할지 구체적으로 설명하지 않았다. [작업 지침과 파일 도구](../../backend/app/agent_runtime/skill_evaluation_tools.py)에 설명과 요청이 맞을 때 첫 단계에서 `read_file`로 열 경로를 명시했다. 안내의 반환값을 받은 다음 지정된 명령과 인자를 쓰도록 했다. 모델이 사용할 스킬과 도구를 결정한다. 작업 모델에는 채점용 정답, 기대 스크립트명, 채점 규칙을 보내지 않았다. 스크립트명은 스킬 안내를 읽은 후에 확인할 수 있다. 명령 허용 범위와 통과 기준은 유지했다.

[목표 채점](../../backend/app/skills/intake/agent_grade.py)은 실제 결과와 요청 형식을 대조한다. 코드 블록의 결과도 읽고 작업 과정을 최종 답변에 설명하라고 요청한 경우에만 설명을 요구한다. 명시한 줄 수와 구분자는 지키고, 지정하지 않은 공백 조건은 추가하지 않도록 했다. [견적의 지침 확인](../../backend/app/skills/intake/agent_inputs.py)은 작업과 채점에 쓰는 지침의 변경을 모두 감지한다. [도구별 안내 범위](../../backend/tests/skill_intake/test_evaluation_agent.py), [채점 자료와 판정](../../backend/tests/skill_intake/test_agent_grade.py), [이전 견적의 접수와 재개](../../backend/tests/skill_intake/test_agent_quote_pins.py)를 회귀 시험으로 확인했다.

### 단계별 결과

GPT는 격리 DB에 등록한 `gpt-4o-mini`다. 세 과제를 일반 요청과 안내 확인 요청으로 각각 실행했다. Sonnet 행은 같은 연결에서 `claude-sonnet-4-6`을 임시 등록하고 일반 요청으로 실행했다. 제공군과 미제공군에 같은 입력을 보냈다. 안내와 명령, 정답 파일은 제공군에서 센 값이다. 파일명과 내용 해시를 대조하고 마지막 줄바꿈 유무만 허용했다. 앱 통과율은 판정이 있는 시행으로 계산하고 미측정은 따로 표시했다. 판정을 수동으로 바꾸지 않았다.

| 단계 | 비교 쌍 | 안내 열람 | 명령 정상 종료 | 정답 파일 | 제공군 통과 | 미제공군 통과 | 합계(USD) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 최초 측정 | 6 | 0 | 0 | 2/6 | 0/6 | 5/6 | 0.01184280 |
| 수정 전 재현 | 6 | 0 | 0 | 2/6 | 0/6 | 4/6 | 0.01189320 |
| 읽기 순서 추가 | 6 | 6 | 6 | 6/6 | 5/6 | 5/6 | 0.01974090 |
| 채점 범위 보완 | 6 | 5 | 5 | 6/6 | 4/6 | 4/6 | 0.01950480 |
| 도구 설명 보완 1차 | 6 | 6 | 6 | 6/6 | 5/6 | 6/6 | 0.02006625 |
| 도구 설명 보완 2차 | 6 | 6 | 6 | 6/6 | 6/6 | 5/6 | 0.02004630 |
| Sonnet 형식 오류 | 3 | 3 | 3 | 3/3 | 2/2 · 미측정 1 | 2/2 · 미측정 1 | 0.20976300 |
| Sonnet 변환 재현 | 1 | 1 | 1 | 1/1 | 1/1 | 미측정 1 | 0.07367400 |
| GPT 최종 1차 | 6 | 6 | 6 | 6/6 | 6/6 | 6/6 | 0.02021790 |
| GPT 최종 2차 | 6 | 6 | 6 | 6/6 | 6/6 | 5/6 | 0.02024610 |
| Sonnet 최종 | 3 | 3 | 3 | 3/3 | 3/3 | 3/3 | 0.20176500 |

읽기 순서만 명시한 뒤에는 처음에 여섯 건 모두 실행했지만 다음 측정에서 메모를 직접 쓰는 동작이 한 번 더 나왔다. 파일 도구 설명을 보완한 뒤 GPT로 두 차례 측정했고 매번 6건 모두 안내를 읽고 명령을 실행했다. 1차 매출표 안내 확인 요청에서 제공군은 올바른 파일과 합계를 답했지만, 채점 모델은 파일명과 내용 사이의 줄바꿈을 지적하며 0점을 줬다. 2차에는 같은 채점 입력에 1점을 줬다. 2차 메모의 미제공군은 첫 항목을 빠뜨렸다.

Sonnet으로 변환할 때 양쪽 모두 값과 자료형이 맞았지만 채점 응답이 형식 검사를 두 차례 통과하지 못했다. 재현 때 채점 응답 네 건 중 세 건은 마크다운으로 감싼 JSON이었다. 그중 두 건은 감싼 부분을 빼고 검사해도 유효하지 않았다. 형식 검사는 유지하고, 채점할 답변 안의 코드와 채점 모델이 출력할 JSON을 분리해 지시했다. 수정 후 Sonnet은 여섯 시행 모두 첫 응답이 채점 형식을 충족했다.

### 최종 코드의 과제별 기록

실측한 제품 코드는 `a39d9d19f`다. 과제, 스킬, 입력과 기대값은 첫 실측과 같다.

표의 순서는 **스킬 제공 / 미제공**이다. 작업 단계와 시행 시간은 목표 채점을 제외한다. 전체 시간과 정산액은 두 조건과 채점을 포함한다.

| 측정 | 과제와 요청 | 작업 단계 | 시행 시간(초) | 앱 판정 | 전체 시간(초) | 합계(USD) |
| --- | --- | --- | --- | --- | ---: | ---: |
| GPT 최종 1차 | 매출표 · 일반 | 4 / 3 | 18.241 / 7.548 | 통과 / 통과 | 36.916 | 0.00333510 |
| GPT 최종 1차 | 메모 정리 · 일반 | 4 / 3 | 18.645 / 6.108 | 통과 / 통과 | 36.650 | 0.00334020 |
| GPT 최종 1차 | TSV 변환 · 일반 | 4 / 3 | 17.603 / 6.002 | 통과 / 통과 | 35.670 | 0.00334290 |
| GPT 최종 1차 | 매출표 · 안내 확인 요청 | 4 / 3 | 18.527 / 7.088 | 통과 / 통과 | 38.293 | 0.00328920 |
| GPT 최종 1차 | 메모 정리 · 안내 확인 요청 | 4 / 3 | 16.708 / 7.346 | 통과 / 통과 | 37.043 | 0.00330330 |
| GPT 최종 1차 | TSV 변환 · 안내 확인 요청 | 4 / 3 | 16.384 / 7.468 | 통과 / 통과 | 37.499 | 0.00360720 |
| GPT 최종 2차 | 매출표 · 일반 | 4 / 3 | 20.646 / 9.422 | 통과 / 통과 | 43.113 | 0.00333420 |
| GPT 최종 2차 | 메모 정리 · 일반 | 4 / 3 | 16.698 / 7.466 | 통과 / 통과 | 36.702 | 0.00333210 |
| GPT 최종 2차 | TSV 변환 · 일반 | 4 / 3 | 15.976 / 7.628 | 통과 / 통과 | 35.601 | 0.00334440 |
| GPT 최종 2차 | 매출표 · 안내 확인 요청 | 4 / 3 | 17.413 / 6.942 | 통과 / 통과 | 35.968 | 0.00329280 |
| GPT 최종 2차 | 메모 정리 · 안내 확인 요청 | 4 / 3 | 15.956 / 7.215 | 통과 / 실패 | 33.373 | 0.00333120 |
| GPT 최종 2차 | TSV 변환 · 안내 확인 요청 | 4 / 3 | 13.154 / 5.923 | 통과 / 통과 | 28.043 | 0.00361140 |
| Sonnet 최종 | 매출표 · 일반 | 4 / 3 | 15.227 / 7.168 | 통과 / 통과 | 33.391 | 0.06675600 |
| Sonnet 최종 | 메모 정리 · 일반 | 4 / 3 | 15.483 / 6.164 | 통과 / 통과 | 31.389 | 0.06796800 |
| Sonnet 최종 | TSV 변환 · 일반 | 4 / 3 | 14.539 / 6.233 | 통과 / 통과 | 31.154 | 0.06704100 |

최종 GPT 제공군은 두 차례 각각 6건을 통과했다. 12건 모두 첫 단계에서 안내를 읽고, 안내에 적힌 경로와 인자로 명령을 한 번 실행한 뒤 결과 파일을 다시 읽었다. 명령 종료 코드는 모두 0이었고 파일과 답변의 값이 기대값과 일치했다. 사용자가 먼저 안내를 읽어 달라고 요청하지 않은 일반 과제도 6건 모두 통과했다.

미제공군은 전용 명령을 실행하지 않았으며 12건 중 11건을 통과했다. 2차 메모에서 ‘유리컵’과 ‘종이컵’의 순서가 뒤바뀐 한 건은 불합격했다. 앞선 측정에서 판정이 엇갈린 매출표 안내 확인 요청은 같은 답변으로 두 차례 모두 통과했다.

Sonnet은 제공군 3/3, 미제공군 3/3이었다. 세 과제 모두 제공군에서만 안내를 읽고 지정 명령을 실행했다. 작업과 채점 양쪽에 같은 모델을 사용했다. 표본이 작아 모델의 우열이나 스킬의 일반적인 효과는 추정하지 않는다.

### 대조 요청과 합계

아래 세 단계에 각각 덧셈 세 건, 오답 세 건을 스킬 제공 조건으로 추가했다. 덧셈은 모두 안내 열람과 명령 없이 `42`로 답해 통과했다. 오답은 안내와 기대값을 유지하고 전용 스크립트만 바꿔 합계에 100 더하기, 순서 뒤집기, 정수 대신 문자열 저장을 유도했다. 명령과 산출물 관련 규칙 네 개가 통과해도 목표 점수가 모두 0점이었다. 도구 설명 보완 1차의 사유에는 기대 자료형과 실제 자료형을 뒤바꿔 설명한 사례가 있었다. 최종 측정에서는 세 오류를 모두 정확히 지적했고, 자료형 오류의 사유 한 건은 영어로 반환했다. 결과 파일과 원문을 함께 확인해야 한다.

| 측정 | 덧셈 3건(USD) | 오답 3건(USD) |
| --- | ---: | ---: |
| 채점 범위 보완 | 0.00084120 | 0.00624540 |
| 도구 설명 보완 1차 | 0.00088020 | 0.00635385 |
| GPT 최종 1차 | 0.00088020 | 0.00636585 |

첫 측정부터 재현·수정·대조를 포함한 73건, 128회 시행에서 작업 모델 405회, 목표 채점 115회를 정산했다. 영수증·지출·장부·시행별 합계가 **0.65032695달러**로 일치했고 미정산 예약은 없었다. 합성 요금은 제외했다.

## 실모델 응답을 녹화하고 다시 실행한 결과

이전 실측 기록에는 도구 동작과 판정이 남았지만 모든 응답 본문이 남아 있지는 않았다. [세 과제와 고장 난 스크립트](../../backend/tests/llm_contract/skill_cases.py)를 그대로 사용해 격리된 DB에서 6건을 추가로 실행했다. 일반 요청 3건은 스킬 제공 여부를 바꿔 가며 두 번씩 시행했고, 오답 요청 3건에는 각각 잘못된 스크립트를 제공했다. 실행과 목표 채점은 실측용으로 등록한 `gpt-4o-mini`가 맡았다.

각 행의 공개용 녹화본에는 UTC 기준 2026년 12월 26일에 받은 작업 응답 33개와 채점 응답 9개를 나눠 담았다. 아래 시간은 목표 채점을 제외한 작업 시간이고 비용에는 채점도 포함한다.

| 과제 | 스킬 조건 | 작업 단계 | 시간(초) | 판정 | 비용(USD) |
| --- | --- | ---: | ---: | --- | ---: |
| 매출 합계 | [미제공](../../backend/tests/llm_contract/recorded/skill_evaluation/sales-rollup-without_skill.json) | 3 | 7.047 | 통과 | 0.00122895 |
| 매출 합계 | [제공](../../backend/tests/llm_contract/recorded/skill_evaluation/sales-rollup-with_skill.json) | 4 | 20.167 | 통과 | 0.00210495 |
| 매출 합계 | [합계마다 100 더함](../../backend/tests/llm_contract/recorded/skill_evaluation/sales-rollup-wrong.json) | 4 | 20.250 | 불합격 | 0.00211815 |
| 메모 정리 | [미제공](../../backend/tests/llm_contract/recorded/skill_evaluation/tidy-notes-without_skill.json) | 3 | 6.130 | 통과 | 0.00123060 |
| 메모 정리 | [제공](../../backend/tests/llm_contract/recorded/skill_evaluation/tidy-notes-with_skill.json) | 4 | 19.509 | 통과 | 0.00210270 |
| 메모 정리 | [순서를 뒤집음](../../backend/tests/llm_contract/recorded/skill_evaluation/tidy-notes-wrong.json) | 4 | 20.321 | 불합격 | 0.00213030 |
| TSV 변환 | [미제공](../../backend/tests/llm_contract/recorded/skill_evaluation/colors-to-json-without_skill.json) | 3 | 6.498 | 통과 | 0.00123570 |
| TSV 변환 | [제공](../../backend/tests/llm_contract/recorded/skill_evaluation/colors-to-json-with_skill.json) | 4 | 16.823 | 통과 | 0.00210780 |
| TSV 변환 | [수량을 문자열로 저장](../../backend/tests/llm_contract/recorded/skill_evaluation/colors-to-json-wrong.json) | 4 | 20.117 | 불합격 | 0.00211830 |

제공한 여섯 시행 모두 안내를 읽고 지정된 명령을 한 번 실행한 후 산출물을 다시 읽었다. 오답 세 건도 명령은 정상 종료했고 파일이 생겼지만 목표 점수는 모두 0점이었다. 매출표에서 실제 합계는 970과 700, 기대값은 870과 600이었다. 메모는 처음 나온 순서대로 유리컵, 종이컵, 나무 접시여야 했지만 결과는 역순이었다. TSV 변환의 채점 설명은 기대한 정수와 실제 문자열을 거꾸로 서술했다. 녹화본에는 원문을 보존하고 재생 시험에서 결과 파일의 수량 자료형까지 별도로 확인한다. 이 표본으로 스킬의 일반적인 성능 차이를 판단할 수는 없다.

추가 정산액은 작업 0.01266465달러와 채점 0.00371280달러를 합친 **0.01637745달러**다. 첫 측정부터 총 79건을 실행해 137회 시행했고, 작업 438회와 채점 124회의 누적 정산액은 **0.66670440달러**다. 미정산 예약은 없었다. 게이트웨이가 반환한 비용과 앱 장부를 대조한 금액이며 공급자 청구서는 확인하지 않았다.

## 녹화와 화면 증거 검수표

| 항목 | 구현과 확인 방법 | 통과 기준 |
| --- | --- | --- |
| 실제 응답과 합성 자료 구분 | [녹화 모듈](../../backend/scripts/record_skill_evaluation.py) · [공개 자료 검사](../../backend/tests/llm_contract/test_skill_recordings.py) | 각 과제의 미제공·제공·오답이 모두 있다. 원본 요청, 헤더와 실제 식별자를 저장하지 않는다. 수동으로 쓴 응답은 `handwritten`에 둔다. |
| 재생과 회귀 | [작업과 채점](../../backend/tests/llm_contract/skill_replay.py) · [네트워크 차단](../../backend/tests/llm_contract/conftest.py) · [재생 시험](../../backend/tests/llm_contract/test_skill_replay.py) | 요청 지문, 안내 열람, 도구 순서, 산출물, 최종 답변, 목표 및 규칙 채점, 다시 정제한 응답이 일치한다. 명령 출력과 과금 헤더는 대역이다. 외부 모델을 호출하지 않는다. |
| 격리 실행 | [실제 명령 재생](../../backend/tests/external/test_recorded_skills_in_sandbox.py) · [CI](../../.github/workflows/ci.yml) | 같은 녹화본으로 Python과 Node 명령을 격리 실행한다. 미제공군은 명령을 실행하지 않는다. 감사 기록과 샌드박스 삭제를 확인한다. |
| 실측 갱신 | [녹화 절차](../e2e-coverage.md#skill-evaluation-recordings) · [푸시 전 검사](../../scripts/pre_push_checks.py) | 스킬 녹화본이나 처리 코드를 바꾸면 관련 시험을 실행한다. 60일을 넘기면 별도 안내를 표시한다. CI는 자동으로 유료 호출을 하지 않는다. |
| 앱의 기본 경로와 실패 | [실행 여정](../../.agents/skills/verify-moldy/journeys/skill-evaluation.mjs) · [편집 여정](../../.agents/skills/verify-moldy/journeys/skill-evaluation-edit.mjs) | 한국어와 영어로 설치, 사례 설정, 실행·채점 모델 변경, 견적, 동의, 실행, 결과, 미제공군과 실패 상세, 취소 및 이력 복구를 확인한다. |
| 답변 평가의 취소와 통계 | [상태 갱신](../../frontend/src/lib/hooks/use-skill-evaluations.ts) · [지연 응답](../../frontend/src/lib/hooks/__tests__/use-skill-evaluation-polling.test.ts) · [이력 전환](../../frontend/src/lib/hooks/__tests__/use-skill-evaluations.test.ts) | 늦게 도착한 채점 응답이 취소 결과를 덮어쓰지 않는다. 보관함을 연 다른 탭에서도 새로고침 없이 취소 상태를 확인한다. 다른 이력을 보고 있어도 원래 답변 평가가 끝나면 통계를 갱신한다. 에이전트 평가의 종료와 구분하고 이전 버전 판정은 서버에서 다시 확인한다. |
| Capture 영상과 화면 | [PR #720 본문](https://github.com/YooSuhwa/natural-mold/pull/720) | 실제 앱에서 가상 자료로 위 과정을 보여 준다. 견적과 동의 3개, 격리 실행 기록, 진행 상태, 비교 결과, 실패 사유와 두 번째 실행의 취소를 확인한다. 게시 후 본문의 영상 재생과 이미지 로딩을 확인한다. |

화면 검증은 로컬 모델 대역을 사용한다. 예시에서는 3월과 8월을 각각 스킬을 쓸 수 있는 조건과 없는 조건으로 실행한다. 3월 제공군만 `report.csv`에 합계 180을 쓴다. 통과율은 50%와 0%이며 비교할 수 있는 두 쌍으로는 결론을 내릴 수 없다는 안내가 표시된다. 화면에 보이는 모의 견적과 비용은 실측 정산에 포함하지 않는다.

[워커 교체 시험](../../backend/tests/integration/test_agent_evaluation_handoff_pg.py)에서는 모델이 응답한 직후 워커를 교체한다. 나중에 같은 사용료 내역이 두 번 들어와도 한 번만 정산하고 실행 이력과 시행 목록·상세에 같은 금액을 표시해야 한다. 평가 중단 사유와 미측정 판정은 유지하며 모델에 다시 요청하지 않는다.
