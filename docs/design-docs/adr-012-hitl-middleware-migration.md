# ADR-012: HiTL — 자체 구현에서 LangChain `HumanInTheLoopMiddleware` 로 마이그레이션

## 상태: Phase 1~4 완료, Phase 5 진행 중 (Builder v3 wire 통일)

관련 문서:
- 마일스톤 진행: `9064807d1:HANDOFF.md` (루트)
- 분석 PR: feature/hitl-analysis-and-plan (본 PR)

## Phase 4 결정 회고 (2026-05-06)

옵션 B (ask_user retire) 를 한 차례 시도 후 사용자 검증에서 **자연어 "되물어보기" UX 손실**을 발견하고 즉시 revert. 옵션 A (보존) 가 최종 결정.

핵심 인사이트:
- `HumanInTheLoopMiddleware` = "위험 도구 실행 전 승인 게이트". 도구 호출 시점에만 발동.
- `ask_user` = "사용자 자연어 질문 도구". LLM이 모호한 입력을 받았을 때 사용자에게 옵션을 제시.
- **두 책임은 직교** — 미들웨어가 ask_user를 대체할 수 없다. 옵션 B가 단순화 효과는 있지만 UX 시나리오를 통째로 잃는다.

§5 옵션 B의 표면 사유 ("도구 description의 implicit prompt 오염")는 사실이지만, 그 비용이 UX 손실보다 작다는 트레이드오프 계산이 잘못이었음. 향후 누군가 다시 옵션 B를 시도하지 않도록 본 회고를 명시.

---

## Phase 5 회고 — ADR-012 마이그레이션 종료 (2026-05-06)

Phase 0~5 모두 완료 시 ADR-012 5단계 마이그레이션 전체 종료. Phase 5 진입 시점의 핵심 결정:

- **Router-only 어댑터**: graph 본체 (`builder_v3/graph.py`, `state.py`, `phase{2,3,4,5,7,8}*.py`) 변경 0. backend router/services 가 `decisions_to_builder_response` helper 로 표준 → builder native shape 변환. frontend `decisionToBuilderResponse` 어댑터 (PR #135) 의 책임을 그대로 backend 로 이전 — 동작 변경 0, dual-wire 제거.
- **Phase 6 JSON.parse fallback**: image_choice / image_approval 의 string 분기에 JSON.parse 시도만 추가 (3-5 라인). 기존 dict/string 분기 우선, JSON string 만 신규 처리 — backward compatible.
- **Clean break**: `BuilderResumeRequest.response` 필드 즉시 제거. Phase 2 dual-path transition 학습 (메인 채팅) 적용 — Builder 는 사용자 영향 범위가 좁아 clean break 안전.
- **어댑터 retire**: PR #135 (-18) + 테스트 (-55, 8 가드 retire). Phase 5 PR 자체에 신규 가드 ≥3건 보전 (helper 매핑, 422, JSON.parse).

핵심 학습:
1. **graph 디렉토리는 단일 책임 유지**. wire 어댑터 / 변환 helper 는 services 레이어가 책임. builder_v3/ 안에 `_resume_adapter.py` 두는 것은 graph state machine 의 응집도를 흐림 — services/builder_service.py 안에 helper 두는 것이 올바른 모듈 경계.
2. **Phase 별 wire 통일 vs graph 보존 트레이드오프**: 메인 채팅은 표준 미들웨어 마이그레이션 (graph 행동 변경 포함) 가치 컸음. Builder 는 8-phase deterministic state machine 패턴이라 router-only 어댑터로 wire 만 통일하는 것이 옳음 — 직교 관계 보존.
3. **clean break 가드의 가치**: `test_resume_rejects_legacy_response_field_422` 같은 가드는 단순 negative test 가 아니라 "두 wire 형식의 공존 의도가 없다" 는 ADR 결정을 코드로 잠그는 디자인 락. 향후 누군가 호환성 명목으로 dual-shape 다시 추가하는 것을 차단.

---

## 맥락

현재 메인 채팅의 HiTL (Human-in-the-Loop) 은 deep agents 도입 이전에 만들어진 자체 구현. 세 갈래로 분산:

1. `tools/ask_user.py` — LangGraph `interrupt()` 직접 호출하는 special tool
2. `streaming.py:331-367` — `GraphInterrupt` catch + 자체 SSE INTERRUPT event emit
3. `routers/conversations.py:813-833` — `POST /messages/resume` + `Command(resume=response)`

미들웨어는 등록만 되고 인스턴스화는 명시 제외 (`middleware_registry.py:419`). `executor.py:477-493` 가 `interrupt_on` dict 만 추출해 자체 처리.

문제:
1. **트리거 모드 무용** — `ask_user` 호출되면 사용자 응답 없이 영원히 멈춤
2. **도구별 정책 불가** — all-or-nothing (ask_user 호출 = 무조건 사람 대기)
3. **Multi tool_call 분산** — 한 AIMessage 의 N tool_call → N interrupt → 사용자 N번 클릭
4. **deep agents 의 SubAgent 상속 / built-in tool 적용 활용 불가**

---

## 결정

### 1. 메인 채팅만 표준 `HumanInTheLoopMiddleware` 로 마이그레이션

```python
from langchain.agents.middleware import HumanInTheLoopMiddleware
from deepagents import create_deep_agent

agent = create_deep_agent(
    model="anthropic:claude-sonnet-4-5",
    tools=[send_email, write_file, ask_user],
    interrupt_on={
        "send_email": True,
        "write_file": {"allowed_decisions": ["approve", "reject"]},
        "ls": False,
        "ask_user": {"allowed_decisions": ["respond"]},  # 자체 도구도 표준 경로 wrap
    },
    checkpointer=postgres_saver,
)
```

근거:
- 트리거 모드: `interrupt_on={"ask_user": False}` 로 자동 승인 가능
- 도구별 정책: 위험도별 차등 (PRD 의 "위험 액션 전 승인" 정확 매칭)
- Multi tool_call 일괄: 한 AIMessage 의 모든 tool_call → 한 interrupt
- LangChain 1.x 안정 + DeepAgents 자동 주입

### 2. Builder v3 는 자체 패턴 유지

**근거** (분석 결과):
- Builder v3 는 8-phase deterministic state machine (`backend/app/agent_runtime/builder_v3/graph.py`)
- 노드가 LLM 호출 사이클이 아닌 **직접** `interrupt()` 호출 — `propose + wait` 분리 (LangGraph 권장 pattern)
- Phase 별 dialog flow 는 "tool_call interrupt" 메타포에 안 맞음
- Stale interrupt 검증 (`pending_tool_call_id`) 도 long-running 멀티스텝 전용 — 일반 채팅 불필요

→ **메인 채팅과 직교 관계.** Builder v3 는 LangGraph native interrupt 사용이 맞음. 표준 미들웨어로 통합 X. wire format 만 선택적으로 통일 가능.

### 3. ResumeRequest payload 표준 형식

```python
# 신규 (Phase 2)
class ResumeRequest(BaseModel):
    decisions: list[Decision]  # length === interrupt_on tool_call count
    # transition 동안: response 필드도 받아 단일 respond decision 으로 변환
    response: str | list[str] | dict | None = None  # @deprecated

class Decision(BaseModel):
    type: Literal["approve", "edit", "reject", "respond"]
    edited_action: dict | None = None  # type=edit
    message: str | None = None         # type=reject | respond
```

LangChain에 결정을 전달할 때 값이 없는 선택 필드는 직렬화에서 생략한다. 키가 없는 상태는 SDK가 허용하지만, 같은 키에 `null`을 넣으면 TypedDict가 기대하는 값의 형식과 달라진다. [결정 직렬화 검증](../../backend/tests/test_hitl_wire.py)

### 4. INTERRUPT SSE event payload 표준화

```typescript
// 표준 (Phase 2)
{ event: 'interrupt', data: {
    action_requests: [{ name: string, args: Record<string, unknown>, description?: string }],
    review_configs: [{ action_name: string, allowed_decisions: ('approve'|'edit'|'reject'|'respond')[] }]
} }
// 기존 (transition 동안 dual emit 가능)
{ event: 'interrupt', data: { interrupt_id: string, value: { type: 'ask_user', question: string, options?: string[] } } }
```

### 5. `ask_user` 도구는 보존 (옵션 A)

옵션 A (선택됨): `ask_user` 도구 그대로 유지 + 표준 미들웨어가 `interrupt_on={"ask_user": True}` 로 wrap.
- LLM prompt / 도구 description 영향 없음
- 자체 `interrupt()` 호출은 미들웨어 호출과 양립 (미들웨어가 tool_call 단계에서 interrupt 발행, ask_user 자체는 빈 도구로 retire 가능)
- 마이그레이션 후 단계적으로 ask_user 단순화

옵션 B (보류): `ask_user` 완전 제거. LLM prompt 변경 필요 + 회귀 위험.

### 6. Frontend UI 활용 — 4 액션은 이미 구현됨

분석 결과:
- `UserInputUI` (ask_user) — `respond` 액션 (free text + single/multi select)
- `ApprovalCard` (request_approval) — `approve` / `reject` / `edit` 모두 지원
- `HiTLContext` + `onResume` callback 패턴

→ **Phase 2 의 UI 작업은 컴포넌트 신규가 아닌 wire 어댑터** + multi-action 큐 처리.

### 7. Multi-action 일괄 큐 처리 (Phase 2)

한 모델 메시지의 여러 도구 호출이 함께 중단되면 카드는 같은 인터럽트의 요청을 차례로 보여 주고 마지막 선택까지 모은 뒤 한 번만 재개한다. 같은 도구라도 다음 인터럽트의 카드는 별도 묶음이다. 일괄 승인에서는 이미 답했거나 거절·수정을 작성 중인 카드를 제외한다. 다른 카드를 검토하는 사이에 현재 카드가 자동 거절되지 않도록 묶음 안의 개별 타이머도 중지한다. [묶음 검토](../../frontend/src/components/chat/tool-ui/grouped-approval-card.tsx) · [카드 묶음 식별](../../frontend/src/lib/chat/group-assistant-parts.ts)

AG-UI는 한 체크포인트에서 대기 중인 결정을 한 요청으로 제출한다. 자식 작업 하나라도 읽기 전용이면 나머지 작업의 응답 버튼도 숨긴다. 사용자가 선택을 마치기 전에 다른 작업의 요청이 바뀌거나 새 체크포인트를 확인하면, 도구 ID와 선택지가 같아 보여도 임시 선택을 비운다. [승인 대상 확인](../../frontend/src/lib/ag-ui/approval-admission.ts) · [일괄 응답](../../frontend/src/lib/ag-ui/chat-actions-interrupts.ts)

입력 초안과 제출 상태도 해당 체크포인트의 액션에 묶는다. 조정 기능이 없는 예전 카드는 단독 미결 액션일 때만 직접 응답할 수 있다. SDK가 먼저 카드를 닫더라도 선택 결과는 서버가 접수했거나 결과를 확인할 수 있을 때 표시한다. [응답 조정](../../frontend/src/lib/chat/hitl-context.ts) · [카드 상태](../../frontend/src/components/chat/tool-ui/approval-card.tsx)

카드는 액션별로 허용한 선택지만 제공한다. 빈 목록이면 응답할 수 없고, 목록 필드 자체가 없던 예전 형식에서는 승인과 거절만 제공한다. 편집 중인 JSON 필드의 구문이 완성되지 않았으면 그 필드는 마지막 유효 값을 유지하므로 다른 필드의 변경을 제출할 수 있다. [편집 가능한 결정](../../frontend/src/components/chat/tool-ui/approval-card.tsx)

복원된 AG-UI 승인 카드와 사용자 입력 카드의 카운트다운은 남은 시간을 보여 준다. 카운트다운이 끝나도 브라우저는 재개를 요청하지 않는다. 만료 처리는 서버가 맡으므로 대화를 다시 연 사람이 의도하지 않은 응답을 보낼 일이 없다. [승인 카드](../../frontend/src/components/chat/tool-ui/approval-card.tsx) · [사용자 입력 카드](../../frontend/src/components/chat/tool-ui/user-input-ui.tsx)

승인 인자는 필드별로 편집해 JSON 문법 오류 하나가 전체 입력을 무효화하는 일을 피한다. 비밀 값은 읽기 전용 마스크로 표시한다. 편집을 승인하면 서버가 체크포인트에서 같은 순서의 액션을 찾아 원래 값을 복원한다. [승인 편집기](../../frontend/src/components/chat/tool-ui/approval-card.tsx) · [서버 복원](../../backend/app/services/conversation_resume_redaction.py)

### 8. APScheduler 트리거는 명시 차단

초기 마이그레이션은 트리거가 채팅 입력을 기다리지 않도록 했다. 현재 예약 실행에서는 도구별 승인 정책을 평가한 뒤 스케줄 설정에 따라 승인함에서 기다리거나 차단 결과를 반환한다. [예약 실행의 승인 처리](../../backend/app/agent_runtime/runtime_preparation.py)

---

## 마이그레이션 단계 (Phase 별 PR)

### Phase 0 — 선행 분석 + ADR (본 PR)
- 코드 변경 없음. ADR-012 + HANDOFF 갱신만.

### Phase 1 — Backend 인프라 (사용자 무영향, ~150 라인)
**Done-when**: 표준 미들웨어 인스턴스가 deep agent 에 주입되지만 SSE wire 는 자체 형식 유지 (dual-path)

- `executor.py`: `interrupt_on` dict → `HumanInTheLoopMiddleware(interrupt_on=...)` 인스턴스 생성, deep agent 에 추가
- `middleware_registry.py`: `human_in_the_loop` 제외 목록 정리 — 미들웨어 정상 인스턴스화
- 신규 단위 테스트: 표준 미들웨어 도구별 interrupt_on 적용 / 트리거 모드 자동 승인

**파일**: `backend/app/agent_runtime/{executor.py, middleware_registry.py}` + 신규 `tests/test_hitl_middleware.py`

### Phase 2 — Wire Format 통합 (사용자 영향, dual-path transition, ~400 라인)
**Done-when**: INTERRUPT event 표준 형식 + ResumeRequest `decisions: [...]` 형식 둘 다 작동, frontend 4 액션 + multi-action 큐 지원

Backend:
- `schemas/conversation.py`: `ResumeRequest{decisions, response?}` (dual-shape)
- `routers/conversations.py:resume_message`: `decisions` → `Command(resume={"decisions": [...]})`. `response` 가 들어오면 단일 respond decision 으로 변환 (transition)
- `streaming.py`: GraphInterrupt catch 시 표준 `{action_requests, review_configs}` 형식 emit. 기존 자체 형식도 dual emit (transition)

Frontend:
- `lib/types/index.ts`: `SSEEventType` 의 interrupt variant 에 표준 + 기존 두 형식 union
- `lib/chat/use-chat-runtime.ts:case 'interrupt'`: 표준 payload 처리 (multi-action 큐)
- `lib/sse/stream-resume.ts`: `{decisions: [...]}` 형식으로 송신
- `HiTLContext` / `useHiTL`: 배열 처리 + 어댑터
- `messages/ko.json`: `chat.approval.respond`, `chat.approval.allActionsCompleted` 등 라벨 추가
- 회귀 테스트 — 표준 형식 + 기존 형식 둘 다 처리

### Phase 3 — Transition 종료 (~80 라인)
**Done-when**: dual-path 제거, 표준 형식만 유지

- backend ResumeRequest 의 `response` 필드 제거
- frontend 의 기존 `{interrupt_id, value}` 처리 코드 제거
- streaming.py 의 자체 INTERRUPT emit 제거 (표준 미들웨어 발행만)

### Phase 4 — `ask_user` 검토 (옵션, ~30 라인)
**Done-when**: ask_user 도구의 의존성 평가 완료, 단순화 또는 retire 결정

- ask_user 의 LLM prompt 영향 분석
- 표준 미들웨어로 충분히 대체 가능하면 도구 제거
- 옵션 선택 UX 보존 필요 시 `ask_user` 의 description 조정

### Phase 5 — Builder v3 wire format 통일 (~150 라인)
**Done-when**: Builder v3 의 ResumeRequest 도 표준 `decisions: list[Decision]` 형식 수신, frontend `decisionToBuilderResponse` 어댑터 retire, graph + state + 8 phase 노드 (phase6 외) 변경 0, 회귀 가드 ≥3건 PASS

**사용자 결정 (2026-05-06)**: Router-only 어댑터 + image_choice JSON.parse fallback + Clean break (dual-path 없음)

작업 항목:
- `decisions_to_builder_response(decisions)` helper 신규 — `backend/app/services/builder_service.py` (graph 디렉토리는 graph/state/nodes 단일 책임 유지, wire 어댑터는 services 가 책임)
- `routers/builder.py` `BuilderResumeRequest{decisions: list[Decision]}` clean break (legacy `response` 필드 제거)
- `routers/builder.py` `resume_message` handler — helper 호출 후 `Command(resume=...)` 전달
- `phase6_image.py` (choice + approval) string JSON.parse fallback 3-5 라인 — backward compatible (기존 dict/string 분기 우선, JSON string 만 추가 처리)
- frontend `lib/chat/builder-resume-adapter.ts` 삭제 (-18) + `__tests__/builder-resume-adapter.test.ts` 삭제 (-55, 8 가드 retire — Phase 5 PR 자체에 회귀 가드 ≥3건 신규로 보전)
- `use-chat-runtime.ts:onResumeDecisions` 어댑터 호출 제거, `ResumeFn` 시그니처 `decisions: Decision[]` 로 갱신
- `stream-builder-resume.ts` 시그니처 + POST body `{decisions, display_text, interrupt_id}`

회귀 가드 (≥3건, 신규):
- `test_resume_accepts_standard_decisions` — 표준 wire 200
- `test_resume_rejects_legacy_response_field_422` — clean break 가드
- `test_decisions_to_builder_response_mapping` — helper 단위
- `test_phase6_choice_accepts_json_string` — JSON.parse fallback 회귀 방지

**보존 (수정 금지)**: `builder_v3/graph.py`, `state.py`, `phase{2,3,4,5,7,8}*.py`, `_helpers.parse_approval_response` (dict|str 호환), `pending_tool_call_id` stale 검증.

---

## 저장된 승인 요청의 복구와 편집

예전 SDK로 저장한 대화도 현재 선택된 체크포인트에 고유 ID가 있는 미결 요청만 다시 승인할 수 있다. 예전 이벤트 저널은 해당 ID가 어느 하위 작업에서 왔는지 보완하는 데 쓴다. 저널에만 남은 요청이나 SDK가 복원하면서 기본 ID를 붙인 요청은 승인 대상으로 표시하지 않는다. 처리한 요청에 새 결정을 제출하면 거절한다. 상위 체크포인트에서 하위 호출을 확인했어도 하위 대화 기록을 복원할 근거가 없으면 그 메시지는 표시하지 않는다.

사용자가 승인 화면에서 인자를 편집하면 서버는 결정의 순서로 원래 도구 호출을 찾는다. 가려진 인자는 체크포인트의 같은 호출에서 복원하고, 도구 이름도 그 호출에서 채운다. 숨긴 값을 복원할 수 없거나 전달할 도구 이름을 확인할 수 없으면 재개를 거절한다. 이렇게 해야 비밀 값을 브라우저에 보내지 않고도 LangChain에 필요한 이름과 인자를 함께 전달할 수 있다.

편집에 마스크가 하나도 없어도 서버는 액션 위치로 도구 이름을 확인한다. [체크포인트 조회](../../backend/app/services/conversation_resume_checkpoint_args.py) · [편집 인자 복원](../../backend/app/services/conversation_resume_redaction.py) · [기존 체크포인트 검증](../../backend/tests/test_ag_ui_pending_checkpoint.py)

## 승인 판단과 실행 재개

### 실행 경로별로 승인을 받을 곳을 정한다

채팅은 대화의 카드에서, 워크플로는 승인함에서 답을 받는다. 예약 실행과 API 배포에는 승인함 대기 또는 차단을 설정한다. API는 승인함을 쓰는 배포의 네이티브 대기 요청에서만 실행 슬롯을 반납하고 기다릴 수 있다. 스트리밍은 차단 결과를 돌려준다. 사람의 결정이 필요해 준비된 실행 리스를 쓸 수 없으면 일반 실행 경로에서 이 정책을 적용한다. 3등급 도구도 이 설정을 따른다. 관리자가 미리 허용한 도구는 묻지 않고 실행하지만, 실행 중에 허용이 풀리면 다시 결정을 기다려야 하므로 이런 도구가 붙은 무인 실행도 리스를 쓰지 않는다. 취소나 권한 상실로 답을 받을 수 없게 된 대기 실행은 종료 처리한다. API와 워크플로는 재개 결과까지 보존하며 스케줄은 종료 상태를 기록한다. [경로별 정책](../../backend/app/approvals/tool_modes.py) · [API 실행](../../backend/app/agent_api/run_execution.py) · [대기 실행 중단](../../backend/app/approvals/emergency.py)

독립 작업의 숨겨진 대화에는 입력할 사람이 없으므로 부모 대화로 승인을 보낸다. 룸에서 지원하는 질문은 룸 도구까지 실행되어 대기 요청이 생겨야 한다. 일반 도구 승인에서 먼저 멈추면 룸에 답할 질문이 생기지 않는다. [질문 도구 구성](../../backend/app/agent_runtime/prepared_run_input_builder.py)

### 회사와 에이전트의 도구 승인 정책

회사의 강제 승인과 도구별 허용 범위를 먼저 적용한다. 회사는 특정 도구에 위험 등급의 기본값과 다른 정책을 정할 수 있다. 허용된 도구에도 추가 승인 조건이 있으면 에이전트의 조건과 함께 검사한다. 강제 승인은 설정 화면에서 잠그고, 명시적으로 완화할 수 있는 조건만 루트 에이전트나 대화의 권한으로 완화한다. 자식은 조건을 강화할 수 있고 부모에게 있던 완화 권한을 물려받아 필수 승인을 해제할 수는 없다. [정책 우선순위](../../backend/app/approvals/tool_modes.py) · [루트·자식 검증](../../backend/tests/test_tool_approval_modes.py)

정책은 도구의 리소스 키로 저장하고 그래프에서 실제 호출되는 이름에 연결한다. 예전 이름은 연결된 도구 하나와 일치할 때만 해석한다. 일치하지 않거나 중복된 이름은 설정에서 확인할 수 있게 하고 승인 완화에는 쓰지 않는다. MCP 도구 이름이 충돌해 바뀌어도 원래 이름이나 참조에 걸린 필수 승인을 유지하며 실행 이름에 지정한 승인 방식도 보존한다. 개별 스킬의 회사 정책이 있으면 이를 우선하고, 없으면 공통 실행 도구의 정책을 쓴다. [저장된 이름의 해석](../../backend/tests/test_tool_approval_modes.py) · [이름을 바꾼 MCP 도구](../../backend/tests/test_hitl_renamed_mcp_tools.py) · [스킬별 정책](../../backend/tests/test_tool_approval_parts.py)

사용자는 미들웨어 설정에서 도구별 조건을 정하고 실행기가 이를 그래프의 인터럽트 설정으로 한 번 변환한다. SDK가 추가하는 파일 도구도 포함하며, 준비된 대화형 그래프는 MCP 탐색에서 확인한 승인 요구까지 합친 뒤 컴파일하고 해시를 계산한다. 연결 확인과 회사 위험 판단을 먼저 마친 뒤 승인 카드를 만든다. 도구 재시도는 그래프 인터럽트를 그대로 전달해야 원래 호출이 대기 상태로 남는다. [미들웨어 설정](../../backend/app/agent_runtime/middleware_registry.py) · [도구 병합](../../backend/app/agent_runtime/runtime/interrupts.py) · [준비된 그래프](../../backend/app/agent_runtime/prepared_run_inputs.py)

백그라운드 작업을 시작할 때는 선택된 자식에게 위임하는 행위와 자식의 도구 실행을 각각 판단한다. 작업 전용 설정이 없으면 기존 위임 도구의 승인 설정을 이어받는다. 자동 허용된 시작 호출도 쓰기 위험 등급으로 감사 기록을 남긴다. [위임과 쓰기 등급](../../backend/tests/test_async_task_approval_policy.py) · [승인 설정 상속](../../backend/tests/test_async_task_approval_policy.py)

### 스킬 초안 시험에만 세션 동의를 적용한다

초안 파일은 승인 없이 편집할 수 있다. 네트워크가 필요 없는 시험 실행에는 사용자가 이 세션 동안 다시 묻지 않도록 동의할 수 있고, 최종 저장에는 매번 별도 승인이 필요하다. 서버는 허용 여부와 선택을 Moldy 확장 필드로 주고받고 동의를 먼저 저장한 뒤 LangChain에는 표준 승인만 전달한다. 그래야 다시 구성한 에이전트가 동의를 읽을 수 있다. 구성 조회와 결정 저장 사이에도 초안이 바뀔 수 있으므로 실행 잠금에서 현재 정책을 확인하고, 실제 시험 호출 직전에도 네트워크 요구를 다시 검사한다. [세션 동의와 재개](../../backend/app/services/conversation_resume_execution.py) · [네트워크 요구 변경 검증](../../backend/tests/test_skill_builder_consent.py) · [최종 저장](../../backend/tests/test_skill_builder_finalize.py)

### 승인함과 알림은 한 요청을 공유한다

대화 카드와 승인함은 같은 서버 요청을 결정한다. 알림을 꺼도 요청은 승인함에 남는다. 다른 탭이나 권한 있는 사용자가 먼저 답할 수 있으므로 백그라운드 작업이 대기 중인 동안 카드 상태를 다시 조회한다. 알림을 보내는 작업은 앞선 수신자의 권한 확인이 실패해도 다음 수신자까지 순회한다. [승인 카드](../../frontend/src/components/approvals/approval-request-card.tsx) · [작업 승인 갱신](../../frontend/tests/unit/hooks/use-task-approvals.test.tsx) · [알림 처리](../../backend/app/approvals/inbox.py)

도구 승인은 실행, 업무 승인은 워크플로 단계, 등록 승인은 등록 대상에 연결한다. 등록 요청은 실행 없이 만들고 대상이 삭제된 뒤에도 이력을 보존한다. 등록 결정을 내릴 권한은 현재 회사의 등록자·관리자 정책으로 판단한다. 요청에 기록된 사용자 ID만으로 결정 권한을 주지 않는다. 결정 이력에는 액션별 결정 종류를 남기고 호출 인자는 실행에서 관리한다. 실행 승인 요청을 기록할 때는 재개와 같은 잠금 순서로 대화와 수신자를 확인하고 아직 그 차례를 소유한 실행만 기록한다. 같은 실행의 삽입을 직렬화해 이벤트 중복으로 다른 미결 요청이 사라지지 않게 한다. [승인 기록 모델](../../backend/app/models/approval_request.py) · [등록 권한](../../backend/app/approvals/registrations.py) · [기록 순서 검증](../../backend/tests/integration/test_approval_recording_order.py)

### 연결 요청과 도구 승인은 각각 재개한다

연결 확인과 도구 승인은 독립된 그래프 단계에 둔다. 둘이 재개 위치를 공유하면 연결 답변이 뒤따르는 도구 승인에 소비될 수 있다. 채팅 루트는 연결을 요청하고, 무인 실행과 직접 답을 받을 수 없는 위임 그래프는 형식이 정해진 차단 결과를 돌려준다. 재시도할 때는 현재 연결과 권한을 다시 조회한다. [연결 확인](../../backend/app/agent_runtime/runtime/connection_guard.py) · [그래프 재개 위치 검증](../../backend/tests/authz/test_runtime_prototypes.py)

연결 요청은 그래프의 첫 재개 위치에서 안정적인 요청 식별자를 얻고 시도 번호로 재질문을 구분한다. 실시간·복원 대화와 빌더 모두 네이티브 요청을 전용 이름의 응답 카드로 바꾼다. 카드는 원래 스레드의 에이전트로 응답한다. 이로써 이름이 같은 일반 도구나 오래된 시도의 답이 현재 연결 요청에 쓰이는 일을 막는다. [연결 카드](../../frontend/src/components/chat/tool-ui/auth-required-card.tsx) · [인터럽트 변환](../../frontend/src/lib/chat/auth-required-interrupt.ts) · [SDK 재개 계약](../../backend/tests/authz/test_g03_scratchpad_canary.py)

### 라이브 카드와 복원된 카드는 같은 호출을 가리킨다

서버는 체크포인트가 가진 네이티브 요청 종류로 질문·계정 연결·도구 승인 양식을 정한다. 질문 이름을 가진 도구의 승인 요청도 해당 액션의 승인 선택지를 따라야 한다. 여러 호출이 검토 설정을 공유해도 선택지는 액션별로 계산한다. 라이브 전송과 재생에는 같은 공개 요청 필드를 쓰고, 대기 중이지만 체크포인트 세부 내용을 읽을 수 없으면 액션 목록을 비워 둔다. 식별자가 빠진 SDK 이벤트에 표시용 ID가 필요하면 전체 조회에서 중복되지 않게 부여한다. SDK 스케줄러의 작업 경로로 자식 네임스페이스를 추정하지 않는다. [네이티브 양식 결정](../../backend/app/services/ag_ui_read_pending.py) · [이벤트 변환](../../backend/app/agent_runtime/streaming.py) · [SDK 작업 경로 검증](../../backend/tests/agent_runtime/test_langgraph_pending_inputs.py)

질문을 복원할 때는 발행 메시지 안에서 아직 답하지 않은 원래 도구 호출을 찾는다. 형식이 다른 인자는 정규화해 호출마다 카드를 하나만 연결한다. 일치 여부를 확인할 원래 필드와 사용자에게 보여 줄 마스크를 따로 보관하고 접근 정보는 체크포인트에 남긴다. 공유 대화에서 승인 후 이어진 답변을 표시할 때도 같은 도우미 턴에 속한 도구 전용 메시지의 추적 기록까지 모아 승인 전의 근거를 보존한다. [질문 복원](../../frontend/src/lib/ag-ui/chat-actions-interrupts.ts) · [호출 매칭](../../frontend/src/lib/chat/langgraph-runtime/hitl-interrupts.ts) · [공유 기록 표시](../../frontend/src/components/chat/moldy-shared-transcript.tsx)

### 자식 작업과 과거 승인의 재개 범위

재개는 물리적 부모의 현재 체크포인트와 선택된 분기의 미결 작업을 확인한 뒤 수행한다. 일부 결정만 보내면 형제 요청이 남거나 다른 분기가 생길 수 있어 전체 묶음을 원래의 액션·네임스페이스 순서로 보낸다. 예전 경로의 단일 인터럽트 대체 처리는 그 형식에만 적용하고, 재개 워커는 원래 진입 경로와 워크플로 결과 형식을 유지한다. 과거의 부분 재개로 한 요청이 두 행에 걸쳐 있으면 이른 기한을 적용한다. 카드가 워커의 중단 커밋보다 먼저 보이는 경우 서버는 읽기 잠금을 풀고 잠시 기다려 첫 클릭으로 재개할 수 있게 한다. [재개 명령](../../backend/app/conversation_runs/commands.py) · [일괄 제출](../../backend/app/services/ag_ui_resume.py) · [중단 커밋 경합](../../backend/app/services/conversation_resume_execution.py)

부모에도 나타난 자식 요청은 전체 묶음에서 원래 작업과 저장된 네임스페이스를 확인한다. 취소된 자식이 낸 미결 질문도 부모 요청으로 돌리지 않는다. 볼 수 있는 발행 자식이 하나로 확인되어야 승인할 수 있다. 목록의 다음 페이지에 있을 수 있는 작업은 ID로 재조회해 현재 실행·호출과 같은지 확인한다. 예전 형식은 체크포인트로 응답 대상을 확인하더라도 자식 에이전트가 확인되지 않으면 그 계정의 연결 동작을 제공하지 않는다. 부모 승인이 소비된 뒤에는 자식이 후속 실행에 결합될 때까지 다음 명령을 받지 않는다. 목표 화면에도 현재 요청이나 체크포인트를 특정할 수 있을 때만 결정 링크를 제공한다. [자식의 발행 권한](../../backend/tests/test_ag_ui_pending_child_authority.py) · [자식 작업 조회](../../frontend/src/components/chat/ag-ui-child-pending-forms.tsx) · [후속 명령](../../backend/app/services/child_tasks_api.py) · [목표 승인 링크](../../backend/app/services/conversation_goal_interrupts.py)

과거 위임에서 누락된 승인 기록은 원본 체크포인트, 당시의 참여 근거, 현재 권한이 확인될 때만 동일한 고유성 규칙으로 복구한다. 기록된 결정은 원래 실행 위치와 순서가 있는 묶음의 인자 해시로 대조한다. 부모에 복제된 이벤트나 가려진 표시 값만으로는 원본을 확인할 수 없다. 먼저 마스킹 정보를 가진 생산자가 표시용 요청을 기록할 시간을 준다. 이후에도 안전하게 표시할 인자를 확인할 수 없으면 해시만 보존하고 인자를 숨긴다. 예전 워커가 검토할 표시 내용을 남기지 않은 복구 요청에는 거절만 허용한다. [복구와 제출](../../backend/app/services/ag_ui_resume.py) · [기록된 표시값](../../backend/app/approvals/recorded_interrupts.py) · [과거 결정 대조](../../backend/tests/test_ag_ui_snapshot_approval_decisions.py) · [거절만 허용하는 복구](../../backend/tests/test_ag_ui_resume.py)

### 룸 응답은 검토한 질문과 실행에만 쓴다

룸은 현재 정책과 인증된 네이티브 작업·호출·응답 위치를 확인한 뒤 원래 승인한 체크포인트에 검증된 명령을 전달한다. 체크포인트가 대기 작업과 저장된 전송을 다르게 표현할 수 있어 도구별 결과 형식도 함께 검증한다. 같은 요청 묶음의 형제에 응답할 수 있지만, 승인함 행이 없는 요청은 네이티브 체크포인트에서 식별해야 한다. 검증에 필요한 제품별 기록이 불완전하면 재개를 거절한다. [룸 재개 검증](../../backend/app/approvals/room_product_tool_resume.py) · [체크포인트 식별](../../backend/app/conversation_gate/room_approval_checkpoint.py) · [형제 요청 확인](../../backend/app/services/conversation_run_creation.py)

선택지 번호는 그 질문 안에서만 유효하다. 응답을 원래 명령, 질문 위치, 전체 선택지와 표시 토큰에 묶고 직접 입력과 기존 항목 선택을 구분한다. 같은 시도에서 질문이 반복되거나 자격증명 변경으로 다른 선택지만 바뀌어도 이전 답을 재사용할 수 없다. [응답 결합](../../backend/app/services/room_answer_options.py) · [선택지 변경 검증](../../backend/tests/rooms/test_room_option_answers.py)

### 승인 대기 중 받은 추가 지시

재개 중인 실행에는 처리한 인터럽트 ID도 남을 수 있다. 서버가 대화 잠금 아래 현재 승인 상태를 보고 추가 지시를 보류하고, 후속 실행으로 넘길 때도 같은 미결 묶음에 대한 유효한 사람의 결정을 확인한다. 승인이 만료되면 거절로 재개할 수 있어도 보류 지시는 재검토 대상으로 돌린다. 예전 데이터에서 원래 묶음을 확인할 수 없을 때도 살아 있는 다른 형제 승인을 근거로 쓰지 않는다. 룸은 같은 물리 실행에서 승인받은 증거를 한 번만 소비하며 자동 만료와 연결 취소에는 지시를 넘기지 않는다. 자식 그래프에서는 미결 도구 호출의 결과가 모두 기록된 뒤에야 지시를 삽입해 모델 제공자가 요구하는 메시지 순서를 지킨다. [지시 접수 경합](../../backend/tests/test_conversation_run_steers_service.py) · [승인 만료](../../backend/tests/test_approval_inbox.py) · [룸 후속 지시](../../backend/app/services/room_followup_held.py) · [자식 입력 순서](../../backend/app/agent_runtime/delegated_child_control.py)

### 변경된 MCP 도구 정의의 승인

발견한 도구 정의가 바뀌면 모델에는 마지막으로 승인한 정의를 제공한다. 검토 결정은 그때 본 버전과 대상 도구에만 적용한다. 다른 도구와 기존 서버 승인을 유지하고 결정을 처리한 뒤 탐색 캐시를 비워 다음 실행이 검토 결과를 읽게 한다. [도구 버전](../../backend/app/schemas/mcp.py) · [검토 결정](../../backend/app/approvals/inbox.py) · [모델에 제공하는 정의](../../backend/app/services/chat/runtime_context.py)

## 위험 + 완화

| 위험 | 완화 |
|------|------|
| Wire format 변경 = breaking change | dual-path transition window — 한 PR 에서 둘 다 받기, 4 PR 후 제거 |
| Multi-action UI 신규 디자인 부재 | `ApprovalCard` 가 이미 단일 액션 지원 — 배열 렌더링 + 일괄 확정 버튼 추가만 |
| `ask_user` LLM prompt 변경 시 회귀 | Phase 4 까지 ask_user 보존, 충분한 회귀 테스트 후 결정 |
| Builder v3 graph 영향 | Router-only 어댑터로 graph + state + 대부분 노드 변경 0. phase6 image_choice/approval 만 backward-compatible JSON.parse fallback 추가 (기존 dict/string 분기 우선, JSON string 만 신규 처리). 회귀 가드 ≥3건으로 매핑 + 422 + JSON.parse 검증. |
| 트리거 모드에서 interrupt 발생 시 hang | 트리거 호출 시 `interrupt_on` config 강제 override, 회귀 테스트 |
| Stale interrupt (오래된 카드 클릭) | Builder 의 `pending_tool_call_id` 패턴을 메인 채팅에도 적용 검토 (Phase 2 내) |

---

## 검증

각 Phase PR 마다:
- `cd backend && uv run alembic upgrade head && uv run ruff check . && uv run pytest tests/ && uv run pyright app/ tests/`
- `cd frontend && pnpm lint && pnpm test --run && pnpm build`

Phase 별 신규 회귀 테스트:
- Phase 1: 도구별 interrupt_on 적용 / 트리거 모드 자동 승인
- Phase 2: 표준 + 기존 wire 양쪽 작동 / multi-action 일괄 처리
- Phase 3: 기존 wire 제거 후 회귀 0
- Phase 4: ask_user retire 시 LLM prompt 회귀
- Phase 5: builder graph state 회귀 0

수동 e2e:
- 일반 도구 (e.g. write_file) 호출 → approve/reject/edit 각 액션 동작
- multi tool_call (e.g. delete_file + send_notification) 동시 emit → 배열 검토 → 일괄 결정
- ask_user 호출 → respond 동작
- 트리거에서 interrupt-가능 도구 호출 → 자동 승인

---

## 결정 근거 요약 (TL;DR)

deep agents 도입 후 자체 HiTL 구현이 표준 미들웨어의 가치 (도구별 정책 / SubAgent 상속 / 트리거 자동 승인 / multi tool_call 일괄) 를 막고 있다. 메인 채팅을 표준 `HumanInTheLoopMiddleware` 로 마이그레이션하면 (a) 트리거 모드에서 HiTL 정책 의미 있게 적용 가능, (b) 도구별 위험도 차등 (PRD 의 핵심 시나리오), (c) 한 AIMessage 의 multi tool_call 사용자 클릭 1번. Builder v3 는 deterministic state machine 패턴이라 직교 관계, 자체 유지가 맞음. 비용은 5 Phase, 약 800 라인, 회귀 위험은 dual-path transition 으로 완화.
