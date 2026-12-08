# ADR-022: Versioned Runtime Policy Lifecycle

<!-- runtime-policy-contract: RuntimePolicyV1; schema=1; migration=m72_runtime_policy_snapshot; status=accepted -->

- Status: Accepted
- Date: 2026-09-05
- Decision owners: Moldy runtime and persistence boundaries

## Context

An agent is mutable configuration: its tools, model, middleware, and runtime
policy can change after a conversation starts. A conversation, however, must be
reproducible across retries, resumes, scheduled executions, and API calls. If a
resume silently picked up the agent's newest policy, the same checkpoint could
gain filesystem writes, lose Todo state, or summarize with a different context
budget.

M71 added nullable `agents.runtime_policy`. M72 added the immutable policy tuple
to `conversations` and provenance columns to `conversation_runs`. These two
migrations separate configuration for future conversations from execution
provenance for an existing conversation.

## Decision

### Canonical policy

`backend/app/agent_runtime/runtime_policy.py` defines the only accepted persisted
shape, `RuntimePolicyV1`. Pydantic strict mode rejects unknown fields and coerced
versions. The canonical JSON is UTF-8, key-sorted, compact JSON; its SHA-256 is
the policy hash. The persisted object fixes `version: 1` and always includes three
base branches:

- filesystem mode: `inspect` or `artifact_write`;
- Todo projection: enabled or disabled;
- summarization: upstream `automatic` behavior (`mode: auto`) or the sole named
  preset `balanced_context_v1`.

The effective policy and its provenance are distinct. `stored` means the
snapshot came from an explicit agent policy, `legacy_compat` means a null or
already-executed legacy conversation uses the compatibility defaults, and
`server_owned` means a fixed server workflow such as Skill Builder owns the
policy.

### Conversation snapshot ownership

`backend/app/services/conversation_runtime_policy.py` locks the conversation and
agent rows before resolving the policy. The first writer stores the canonical
JSON, version, hash, and source on the conversation. Later executions parse and
verify that tuple instead of rereading mutable agent configuration. The tuple is
therefore immutable for the conversation's lifetime.

Normal durable `ConversationRun` records copy version, hash, and source from the
conversation for resume audit. Agent API and trigger services call the same
conversation snapshot resolver, although their separate run tables do not own
the copied tuple. Legacy prior-execution detection checks `ConversationRun`,
`AgentApiRun`, and `AgentTriggerRun` so an old conversation is not reinterpreted
under a newly edited policy.

Resume requires exact equality of version, hash, and source between the parent
`ConversationRun` and the conversation snapshot. A parent whose three fields
are all null may be backfilled only when the conversation source is
`legacy_compat` or `server_owned`. Partial nulls and every other mismatch fail
closed with `RUNTIME_POLICY_SNAPSHOT_INVALID`, which the run service exposes as
a conflict rather than starting or resuming execution.

### Capability enforcement

An explicit `stored` policy is hydrated only at the shared graph-build boundary:

- `inspect` exposes list/read/glob/grep; `artifact_write` additionally exposes
  write/edit, scoped to the conversation artifact tree. Delete and shell-like
  capabilities are not part of either stored-policy filesystem surface.
- Caller-supplied tools with reserved Deep Agents names are removed before the
  canonical filesystem, Todo, summarization, and subagent capabilities are
  installed.
- Filesystem permission lists are attested and reconstructed. Missing, copied,
  mutated, malformed, or over-broad attestations become an explicit deny-all
  rule because an absent Deep Agents permission list would otherwise allow.
- Todo middleware and the thread-state Todo projection both follow the
  snapshotted `todo.enabled` value.
- `auto` delegates parameter computation to Deep Agents 0.7.11.
  `balanced_context_v1` requires a positive model context-window capability and
  otherwise fails with `RUNTIME_SUMMARIZATION_POLICY_INVALID`.
- Parent-to-child filesystem propagation reconstructs permissions without
  broadening the parent's allowed operations or actor paths. Invalid trusted
  child names and invalid parent permission boundaries fail closed; a
  declarative child missing the identity required by a scoped backend is
  rejected before construction.
- Filesystem policy does not implicitly approve non-filesystem tools. Explicit
  `interrupt_on`/HiTL policy remains the authority for those tools.

The implementation boundaries are
`runtime_policy_capabilities.py`, `runtime_policy_parent_permissions.py`,
`runtime_summarization_policy.py`, `runtime_component_builder.py`, and
`conversation_agent_protocol_state_snapshot.py`.

### API, marketplace, and frontend boundaries

For runtime-policy data, agent create/update APIs accept only `runtime_policy`.
Responses may project the effective policy and source, but clients do not set
effective/source/hash or conversation snapshot metadata. Marketplace and Agent
Blueprint imports canonicalize the portable policy and reject reserved keys
such as `effective`, `source`, `hash`, `snapshot`, and the `runtime_policy_*`
provenance fields.

Saving or copying the displayed effective policy would turn an inherited default into
an explicit override. Agent settings, marketplace packages and deployment payloads
therefore carry only the agent's stored policy.

The agent creation and settings UI exposes filesystem, Todo, and summarization
choices and blocks a preset incompatible with the selected model context
window. `NEXT_PUBLIC_CHAT_RUNTIME` chooses the legacy or LangGraph v3/Deep
Agents runtime transport path only; it is not a policy input and cannot change a
conversation snapshot.

## Migration and rollback

- M71 introduces the nullable agent policy without changing legacy behavior.
- M72 backfills conversations with the compatibility policy and SHA-256. Skill
  Builder conversations use `server_owned`; other backfilled conversations use
  `legacy_compat`. Existing `conversation_runs` receive the owning
  conversation's provenance.
- Changing an agent policy is the rollback/forward mechanism for **new**
  conversations. Existing snapshots remain stable.
- Rolling back the policy schema or version is not a flag flip. It requires an
  explicit data migration and compatibility decision for persisted snapshots,
  hashes, checkpoints, and resumable runs.

## Security considerations

Snapshot validation is all-or-none and recomputes the canonical hash. Partial,
malformed, non-canonical, source-incompatible, or tampered tuples fail closed.
Permission construction trusts only fresh attested values, keeps protected
runtime trees denied, and terminates with a global deny. Child policies cannot
broaden parent permissions. Portable marketplace payloads cannot forge server
provenance. Errors expose stable codes rather than reflecting stored payloads.

## Testing strategy

The contract is covered at four layers:

1. strict parse, canonical JSON/hash, source, tamper, and null-tuple unit tests;
2. transactional first-writer-wins, prior-execution compatibility, copied run
   provenance, and resume mismatch service tests;
3. filesystem attestation, reserved-tool replacement, Todo projection,
   summarization hydration/error, and child-narrowing runtime tests;
4. agent API/UI and LangGraph v3 E2E scenarios for persisted choices, thread
   state, HITL, Todo behavior, and resume.

The documentation gates derive dependency versions and migration head from
tracked source, require this ADR's canonical contract marker, and require its
ADR index and documentation-inventory entries.

## Alternatives considered

### Resolve from the agent on every run

Rejected because editing an agent would retroactively change resumable
conversations and checkpoint capability boundaries.

### Snapshot only a hash

Rejected because execution would still need mutable external configuration to
reconstruct behavior, and a hash cannot by itself hydrate middleware.

### Let each client or run choose effective provenance

Rejected because untrusted callers could forge server ownership or broaden
capabilities. The server derives provenance and owns snapshot creation.

### Treat the frontend runtime flag as policy

Rejected because a deployment transport rollout must not mutate persisted
execution semantics.

## Consequences

Positive consequences are reproducible resumes, auditable provenance, explicit
capability boundaries, and safe agent-policy iteration for future
conversations. Costs are an additional locked read on first execution, policy
version migration obligations, and fail-closed errors when legacy or stored
metadata is inconsistent.

## Legacy retirement criteria

`legacy_compat` and the all-null parent-run exception may be removed only after
an observation period proves that every executable conversation has a valid
snapshot, every resumable `ConversationRun` has matching provenance, and no
Agent API or trigger history still depends on null-era interpretation. Removal
is a separate approved migration with rollback and full runtime/E2E gates; it is
not part of this ADR's current implementation.

## 설정 상속과 호환성

### 기능 설정과 적용 시점

대화의 런타임 정책 스냅숏은 첫 실행을 준비하면서 확정한다. 기존 대화에서 새 턴을
시작해도 해당 대화의 정책 버전을 사용한다. 반면 회사·조직의 `chat.steer`는
각 런을 생성할 때 회사·조직 행의 잠금 아래에서 판정해 런 메타데이터에 보관한다.
실행 그래프는 일반·사전 준비 경로 모두 이 값을 사용한다. 관리자가 설정을 바꾸면 같은
대화의 다음 런에도 적용된다. 이미 구성한 그래프의 미들웨어는 교체하지 않는다.

새 보충 지시를 받을 때에는 요청자의 현재 회사·조직, 대화 소유권, 실행 권한과
기능 설정을 다시 검사한다. 관리자가 기능을 끄면 이후 접수는 즉시 막힌다.
기존에 접수한 지시의 영수증은 계속 조회할 수 있다. 사용자의
`chat.running_enter`는 실행 중 단축키만 바꾸며, 런의 권한이나 기능 상한을
변경하지 않는다.

대화 정책 스냅숏을 처음 확정할 때 에이전트 정책이 비어 있으면 회사의
`artifact_write`와 `todo` 기본값을 적용한다. 회사가 기능을 `disabled`로
제한하면 개별 에이전트에도 그 상한을 적용한다. 이미 스냅숏을 가진 대화는
기존 버전을 유지한다. 도구 승인과 실행 시점 권한 검사는 계속 적용한다.

### 설정 상속과 기존 조직의 선택

회사의 저장값이 없으면 회사 유형별 기본값을 적용하고 조직은 회사 설정을 상속한다. 화면에는 저장값과 실제 적용값, 제한이 걸린 범위를 함께 보여 준다. 상위에서 기능을 끄더라도 개인·에이전트의 선택과 한도는 남긴다. 같은 화면에서 직접 끈 기능은 다시 켤 수 있고, 개인의 끔 상태가 에이전트 편집 권한까지 막지는 않는다. 이전 대화 참조를 다시 허용하면 상위 정책을 따르게 한다.

목표 기능에 미리 참여한 조직은 회사와 조직 양쪽 모두 선택을 저장하지 않은 동안 종전 참여 자격을 유지한다. 인박스에서 알림과 독립 작업 설정을 분리할 때는 회사의 명시적 선택, 당시 설치 스위치와 기존 이용 이력을 반영한다. 선택도 이용 기록도 없는 회사에는 새 기본값을 덮는 설정을 만들지 않는다. [목표 설정](../../backend/app/services/conversation_goal_service.py) · [설정 적용 범위](../../frontend/src/features/feature-settings/lib/setting-block.ts) · [인박스 마이그레이션 검증](../../backend/tests/integration/test_conversation_inbox_migrations.py)

### 설정 편집과 이전 정책의 호환성

에이전트 생성 요청은 정책을 건드리지 않았으면 필드를 생략하고, 서버 권장값을 명시적으로 선택했을 때만 null을 보낸다. 선택 사항인 도구 승인, 대화 참조, 비동기 하위 에이전트, 목표 설정은 기본 동작과 다를 때만 정책 JSON에 넣는다. 기본적으로 이전 대화 참조와 목표는 허용하고 다른 대화에 요청을 보내는 기능은 꺼져 있다. 초안 비교에도 같은 기준을 써야 옛 정책을 열었다는 이유만으로 변경 표시가 생기거나 저장된 해시가 달라지지 않는다.

시각 편집기와 설정 폼은 초안과 저장 동작을 공유한다. 저장 시 사용자가 바꾼 필드만 최신 서버 설정에 합쳐, 화면에서 편집할 수 없는 매개변수와 같은 종류의 미들웨어 여러 개, 다른 편집에서 갱신한 옵션을 보존한다. 새 항목이나 수정한 항목은 설치된 카탈로그로 검증한다. 기존 설정은 읽어 제거할 수 있으며, 지원이 종료된 항목은 모델 준비와 실행에서 제외한다. 특히 호스트 명령이나 검색 기능이 저장된 이전 설정을 통해 되살아나서는 안 된다.

호환되는 이전 도구 호출 한도는 실행 단위 한도로 해석한다. 대화 단위 한도만 저장돼 있으면 실행 단위 기본 한도를 추가하지 않는다. [정책 직렬화](../../backend/app/agent_runtime/runtime_policy.py) · [편집 시 병합](../../frontend/tests/pages/agent-settings-draft.test.ts) · [기존 매개변수 검증](../../backend/tests/test_middleware_params.py) · [지원 종료 항목](../../backend/tests/test_middleware_disabled_types.py)

### 도구 승인과 MCP 정의 변경

연결할 때 도구·MCP 서버·스킬의 기본 승인 설정을 사용하고, 에이전트의 재정의는 실행 정책에 저장한다. 회사가 도구 사용 여부와 허용 모드를 제한하며, 미설정 도구에도 적용할 기본 모드를 둔다. 화면은 서버가 계산한 실제 모드를 표시한다. 에이전트 위임에는 별도 위험 등급을 붙이지 않는다. 하위 실행이 실제로 호출하는 도구의 위험과 승인을 판단한다.

에이전트 재정의와 대화별 예외는 자원 종류와 ID가 포함된 키에 묶는다. 예전 이름은 런타임에서 이름을 변경하기 전의 값으로 조회하되 대상이 유일할 때만 연결한다. 중복 이름은 미해결 상태로 드러내고, 설정을 수정할 때 고유 키로 저장한다. 승인 예외가 동명의 다른 도구로 옮겨가는 일을 방지하기 위해서다.

MCP 연결의 지문이 바뀌거나 새 도구·수정된 정의를 발견하면 검토를 거쳐 활성화한다. 변경 정의는 대기 버전으로 보관하고, 지문 도입 이전부터 승인되어 있던 도구는 당시 정의를 이후 변경의 비교 기준으로 쓴다. [도구 정책](../../backend/app/services/tool_policies_admin.py) · [승인 대상 식별](../../backend/app/tools/keys.py) · [MCP 정의 검토](../../backend/app/mcp/review.py)

## 대화 가드레일

### 회사 가드레일의 적용과 버전

기본 제공 템플릿과 회사 템플릿은 참조 접두사로 구분한다. 지정된 회사 기본 템플릿을 찾을 수 없으면 실행을 거부한다. 이전 템플릿으로 돌아갈 때는 그 규칙으로 새 버전을 발행해 이후에도 과거 버전을 조회할 수 있게 한다. 에이전트가 다른 템플릿이나 끔을 선택해도 회사가 잠근 규칙은 적용한다. 위험도별 동작을 편집할 때 전체 갱신 API에는 현재 모드와 템플릿도 전달하고, 선택적 도구 승인 항목을 생략한 요청은 기존 값을 유지한다.

사용자 입력은 원문을 보존하며 입력 단계에서 차단 또는 경고한다. 승인은 동일한 결정을 재개할 수 있는 도구 인자 단계의 결정적 규칙에 한정한다. 예전 사용자 정의 개인정보 탐지 설정은 저장된 매개변수를 사용하되 같은 값을 가드레일로 이미 처리하면 중복 변환을 생략한다. [템플릿 규칙](../../backend/app/guardrails/templates.py) · [정책 결정](../../backend/app/guardrails/policy.py) · [회사 설정 편집](../../frontend/src/features/guardrails/components/guardrail-tool-risk-form.tsx)

### 실행 접수와 재개의 정책 증거

실행을 접수할 때 실제로 읽은 회사 가드레일과 도구 정책을 고정한다. 첨부를 펼친 다음 그 정책으로 본문과 첨부 텍스트를 함께 검사한다. 저장한 정책은 재개할 때 검증하고 읽을 수 없으면 거절한다. 워커 인계는 부모 실행과 선행 실행 관계까지 확인한다. 수락한 그래프의 기능과 승인 대기 중 도구 제한은 그 실행이 끝날 때까지 보존한다. 대기열에 남은 옛 입력과 실행 중 추가 지시에도 접수 시점의 검증 증거가 필요하다. 보호 설정을 켠 뒤 예전에 검증하지 않은 지시가 새로 실행되는 일을 막기 위해서다.

접수 정책의 버전에는 실제 판정을 바꾸는 설정을 반영한다. 기본 동작이 같은 기존 스냅숏의 표현은 유지하고, DB를 직접 읽었다는 증거는 별도로 검증한다. 필수 검사기의 최초 설정과 변경은 같은 잠금으로 직렬화한다. 다른 프로세스가 바꿀 수 있는 필수 설정에는 선택 서비스의 캐시를 증거로 쓰지 않는다. 룸 메시지의 명시적 재시도는 검사기 버전과 정책의 의미를 비교해 무관한 회사 설정 변경을 구분한다. 보호된 요청 영수증을 보존하는 동안에는 해당 다이제스트의 알고리즘 버전을 삭제하는 다운그레이드를 막는다. [가드레일 인계](../../backend/app/guardrails/pinning.py) · [접수 정책 증거](../../backend/app/conversation_gate/policy.py) · [필수 검사기 설정](../../backend/app/conversation_gate/korean_detector.py) · [영수증 마이그레이션](../../backend/alembic/versions/i68_conversation_gate.py)

### 모델 입력과 출력에서 검사하는 데이터

워커는 첨부를 펼치고 에이전트가 지시를 더한 뒤 실제 모델 입력을 검사한다. 개별 필드가 허용됐더라도 조합된 본문과 도구 인자는 다시 판정하며 이어서 실행하는 모델 노드에서도 검사한다. 필수 검사 경로는 검토한 필드와 모델 호출을 대상으로 구성하고 독립 호출 가능한 요약기는 여기서 제외한다. 차단은 마스킹 전 원문에 우선 적용하고, 출력은 내부 미들웨어가 변환·복원한 뒤 다시 검사한다. 서로 다른 마스킹 결과가 겹치면 양쪽이 모두 공개를 허용한 부분만 전달한다.

스트리밍은 뒤 내용에 따라 판정이 바뀌지 않는다고 검증된 검사기 버전에서만 일부 본문을 먼저 내보낸다. 치환 후에는 원문 오프셋을 후속 공개 기준으로 쓰지 않는다. 프로토콜 ID는 서버가 발급한 값임을 확인한 경우에만 탐지 충돌을 따로 처리하며, 회사 필수 규칙과 자격증명 보호는 계속 적용한다. 선택적 한국어 탐지 서비스에는 허용 크기로 요청을 나누고 자체 규칙을 함께 적용해 서비스 중단 시에도 규칙 검사를 유지한다.

한국어 이름을 자연스러운 가명으로 바꿀 때는 조사와 어울리는 어형과 복원 가능한 고유성을 유지한다. 이미 가명인 값은 다시 바꾸지 않고, 실제 도구에 원래 값을 전달하는 것은 해당 규칙이 허용할 때로 한정한다. [모델 호출 경계](../../backend/app/conversation_gate/model_middleware.py) · [스트림 검증](../../backend/tests/test_conversation_gate_stream_text.py) · [한국어 검사](../../backend/app/guardrails/model_pack.py) · [가명 복원 검증](../../backend/tests/test_guardrail_natural_pseudonyms.py)

### 기록과 파생 화면의 공개 범위

분기에서 사용자 메시지를 교체하면 새 입력과 그 메시지에 첨부된 참조를 검사한다. 이전 거절은 해당 호출을 발행한 메시지와 소속 실행에 묶어 재생성·분기 이후에도 유지한다. 공급자가 내용을 여러 블록이나 중복 필드에 넣더라도 조합된 본문과 도구 호출 사본, 첨부를 같은 판정으로 처리한다. 거절된 턴은 후속 모델 입력에서 제외하고, 요약기에는 위치를 보존한 대체 메시지를 보내 저장된 요약 경계가 밀리지 않게 한다. 필요한 마스킹 증거가 없는 과거 대화는 참조할 수 없다.

새 보호 적용을 꺼도 이미 보호된 분기는 결과를 만든 루트 체크포인트의 계보를 따라 읽기와 재개 제한을 유지한다. 웹 대화 본문 전체를 재구성할 수 없는 보관 조각이나 도구 데이터를 일반 조회로 내주지 않고, 느린 조회가 끝난 뒤 현재 정책도 다시 확인한다. 자동 생성 제목은 현재 정책으로 공개할 수 있는 문자열만 검색·표시하고 후보를 제한된 페이지로 조회한다. 대화 변경이 커밋된 뒤 검사기가 응답하지 않으면 제목만 생략해 성공한 변경을 반복하지 않게 한다.

탐지 결과는 전체 문맥으로 중복 여부를 판정한다. 진단·감사에는 허용된 필드명, 분류, 수량만 남기고 사용자 원문이나 DB 예외 문자열은 남기지 않는다. 병렬 실행과 재시도가 같은 결정을 기록할 때는 안정적인 식별자로 중복을 막는다. [이력 처리](../../backend/app/guardrails/history.py) · [요약 입력](../../backend/app/guardrails/middleware.py) · [제목 조회](../../backend/app/conversation_gate/metadata.py) · [감사 이벤트](../../backend/app/guardrails/events.py)
