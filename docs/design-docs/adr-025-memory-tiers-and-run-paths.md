# ADR-025: Memory in Three Tiers, Governed by the Run Path

- Status: Accepted (2026-11-07)
- Date: 2026-11-07
- Decision owners: Moldy runtime, memory and authorization boundaries
- Source: Moldy feature plan v2, item 15 (C6); `docs/exec-plans/active/memory-policy-plan.md`
  (decisions Q1–Q14); PRs #368, #370, #371, #372, #373, #374 and PR-B3b

## Context

Before item 15, every active memory of a person went into the system prompt of every
run, whatever started the run: chat, a schedule, the Agent API or a child agent. A
memory saved from a web page could then steer later runs, the prompt grew with the
number of memories, a delete left copies in proposals and history, and a schedule or an
external caller read the owner's personal memories.

## Decision

### 1. The run path decides what a run may read and write

`AgentConfig.run_path` (chat, trigger, api, channel, subagent, workflow) is set by each entry and,
for a resume, taken from the first run of the resume chain (`memory_paths.origin_run_path`;
a broken chain reads as `channel`). `memory_paths.memory_access` maps it to the scopes a
run may read and whether it gets write tools:

| Path | Personal memory | This agent's memory | Write tools |
|---|---|---|---|
| chat | yes | yes | yes |
| trigger | no | yes | yes (always proposals) |
| workflow | no | yes | no |
| api, channel, subagent | no | no | no |

The person's settings and the agent's override can only narrow this.

승인함에서 재개한 실행도 최초 실행에 기록된 출처를 따른다. 출처를 기록하기 전 데이터만 API·예약 실행의 연결 기록을 조회한다. 예약이 일반 채팅 대화에 연결된 경우도 있기 때문이다. 이전 예약 설정에 호출 모드만 남아 있는 경우에도 예약의 권한을 적용한다. 워크플로 단계는 실행자의 에이전트별 기억을 읽을 수 있지만, 무인 실행의 각 단계가 승인 요청을 쌓지 않도록 쓰기 도구는 제공하지 않는다. [실행 출처 판정](../../backend/app/agent_runtime/memory_paths.py) · [예약과 하위 실행 구성](../../backend/app/agent_runtime/subagents.py)

### 2. Three tiers, each within a budget

1. **Profile documents** in the system prompt: "내 프로필" (every agent) and the
   per-agent "작업 메모", 800 tokens each, one sourced line per fact
   (`memory_profile`). A line is read only while all its sources are active memories of
   the person. A schedule's runs (and their resumes) also read that schedule's
   "예약 메모" (1,500 tokens, fixed sections recent/basics/tips); a successful run ends
   with a proposal (`memory_trigger_memo`) that replaces its "recent" section with lines
   grounded in the run's input and output. A run whose request a guardrail or the model
   provider refused proposes nothing, and its run preview becomes the refused placeholder.
2. **Automatic recall** as a one-off message just before the latest user message, on the
   root agent only (`MemoryRecallMiddleware`; never the checkpoint, the stored events or
   a child agent). Raw-score floors per list (keyword `termShare`, cosine per measured
   `model@dimensions`), RRF ordering, per-scope caps and a 1,500-token budget
   (`memory_recall`). Nothing passing the floors means nothing goes in. Recall is
   computed once per resume chain and recorded without text.
3. **`search_memory`** for the rest, with the same floors; results are framed as
   untrusted data and masked on stored surfaces
   (`protocol_redaction.MEMORY_RESULT_TOOL_NAMES`).

Memories are never listed in the system prompt.

Stored recall events keep memory IDs and mask the text because a conversation may later be
shared. On reload, the owner's recall chip uses those IDs to retrieve the text through the
owner's memory API. A shared snapshot therefore does not carry the owner's private text.
[Recall chip](../../frontend/src/components/chat/memory-recall-chip.tsx)

모델이 기억 도구를 호출한 사실은 재생할 수 있도록 남기되, 도구가 반환한 본문도 회상 이벤트와 동일하게 가린다. 화면을 다시 열면 현재 읽을 수 있는 기억만 표시하므로, 삭제한 기억은 과거 호출을 재생해도 나타나지 않는다. 에이전트의 공유 메모는 그 에이전트를 사용할 수 있는 사람에게 제공하는 참고 자료이고, 예약 메모는 해당 예약과 그 재개 실행에만 제공한다. [저장 이벤트 처리](../../backend/app/agent_runtime/protocol_redaction.py) · [회상 표시 테스트](../../frontend/src/components/chat/__tests__/memory-recall-chip.test.tsx)

#### 회상의 선택과 표시

한국어 키워드 검색은 선택형 OpenSearch의 Nori로 조사와 어미를 분석한다. 기억 인덱스는 PostgreSQL에 두고 분석기에 기억을 저장하지 않는다. 분석기가 없거나 응답 시간을 넘기면 로컬 규칙이 긴 어미부터 살피고 짧은 명사의 어간을 보존한다. 짧은 참조 표현은 직전 회상의 기억을 다시 사용하고 인사·감사에는 별도 기억을 찾지 않는다. 단순한 인사로 무관한 기억이 들어오거나 회상 빈도만으로 순위가 올라가지 않도록, 회상 횟수와 기억을 편집한 시각도 따로 관리한다. [한국어 분석](../../backend/app/text/korean_terms.py) · [회상 선택과 기록](../../backend/app/services/memory_recall.py)

화면에는 대화의 최신 실행에서 참조한 목록을 표시한다. 참조 경로가 없는 이전 기록은 자동 회상으로 표시한다. 설정 화면의 미리 보기는 실제 선택 기준과 제외 사유를 보여 주되 회상 기록을 남기지 않아, 미리 보기 자체가 이후 결과를 바꾸지 않는다. [대화별 회상 목록](../../frontend/src/lib/stores/chat-memory-recall.ts) · [회상 미리 보기](../../frontend/src/app/settings/memory/_components/memory-recall-preview-tab.tsx)

### 3. One write path, and the server decides the origin

Every memory write goes through `memory_writes.write_memory`: checks (high-risk personal
data and pseudonym tokens refused; sensitive, contact, instruction-like and other-person
text marked), erased-text refusal, exact duplicates, then the decision of
`memory_policy.decide_record_write` (approval mode × run path × origin). Only text a
person typed on the memory screens is `user_stated`. A model tool call is
`agent_inferred`, or `tool_derived` once outside content reached the conversation.

Calling an ORM constructor or a SQLAlchemy bulk write directly skips admission.
The write-boundary test checks both forms at their call sites, including paths
that do not pass through an HTTP handler.

외부 자료가 대화에 들어왔는지는 서버가 주입한 그래프 상태로 판정해 대화에 기록한다. 요약으로 원래 도구 메시지가 사라진 뒤에도 그 대화에서 만든 기억은 외부 자료에서 파생된 것으로 취급한다. 기존 기억의 출처는 `legacy`, 새 기억의 출처는 서버가 기록하며, 여러 원본으로부터 파생한 기억은 가장 엄격한 출처를 이어받는다. 같은 내용이 이미 있어도 새 쓰기의 출처와 허용 여부를 확인한다. [기억 도구](../../backend/app/agent_runtime/tools/memory.py) · [서버의 쓰기 결정](../../backend/app/services/memory_service.py)

#### 기존 기억과 승인 기록

승인 원장을 도입하기 전의 기억은 승인 필드가 모두 비어 있을 때에만 이전 형식으로 읽는다. 일부만 채워진 승인 기록에는 온전한 근거가 필요하다. 새 검사에 걸린 이전 기억은 사용자가 검토할 때까지 실행에 제공하지 않는다. 한국어 검사에서는 한글 숫자나 구분자가 섞인 값을 문맥과 길이로 구분해 일상어와 날짜를 보존하고, 출처와 고유명사를 대조할 때에는 뒤에 붙는 조사도 고려한다. [회상 가능 조건](../../backend/app/authz/memory_scope.py) · [기억 내용 검사](../../backend/app/services/memory_checks.py)

#### 정책 조회와 쓰기의 트랜잭션

실행을 준비하거나 기억을 쓰는 트랜잭션 안에서는 정책 기본값을 읽기만 한다. 이때 설정 행을 만들고 커밋하면 호출자가 확보한 잠금이나 진행 중인 쓰기가 끝나기 때문이다. 세션을 직접 연 경로만 기본값을 별도로 저장한다. 에이전트 설정을 처음 저장할 때에는 삭제와 충돌하는 키 공유 잠금으로 생성 기간을 보호하고 커밋된 기본값을 그대로 응답한다. 잠금이 풀린 뒤 다시 조회하면 그 사이 삭제된 행을 참조할 수 있다. [실행 중 정책 읽기](../../backend/app/agent_runtime/runtime/memory_context.py) · [기억 정리](../../backend/app/services/memory_consolidation.py) · [에이전트 설정 저장](../../backend/app/services/agent_memory_settings.py)

### 4. Consolidation writes no new memory sentence

The background job (`memory_consolidation`) gets ids and actions from the system model
and builds every result itself: a merge is the originals joined word for word; a profile
line must carry its sources and contain only numbers, dates and Latin names found in
them. Replacing or removing a person-confirmed memory, a contradiction and a mismatch
with the source message are always proposals and never bulk-approved.

출처와 범위가 같은 기억만 합친다. 정리 제안은 검증한 원안대로 적용하며, 서버가 개별 검토 대상으로 표시한 제안은 일괄 승인에서 제외한다. 원본이 철회되면 파생 기억도 재검토 대상으로 돌리고, 원본이 삭제되면 인용한 프로필 줄을 정리한다. 프로필 편집 시 그대로 둔 줄은 ID와 출처를 유지하고, 새로 쓰거나 고친 줄은 사용자가 쓴 것으로 기록한다. 편집을 시작한 버전으로 저장하며 다른 탭이나 원본 철회가 서버 내용을 바꿔도 작성 중인 초안을 조용히 덮어쓰지 않는다. 에이전트 공유 메모의 제안은 에이전트 편집자가 별도로 심사한다. [정리와 승인](../../backend/app/services/memory_consolidation.py) · [기억의 수명 주기](../../backend/app/services/memory_lifecycle.py) · [프로필 편집](../../frontend/src/app/settings/memory/_components/memory-profile-tab.tsx)

### 5. Company and personal tenants differ only in defaults

The company memory policy (`tenants.settings["memory"]`) has the same keys for both kinds
(`memory_policy.memory_policy_defaults`). The memory vector model is a registered
embedding model (`models.kind = 'embedding'`) chosen there, or none.

사용자는 테넌트가 허용한 모드 안에서 고른다. 개인 기억은 여러 에이전트에서 쓰이므로 첫 사용 때 모드를 선택하도록 안내한다. 안내를 닫은 상태는 해당 브라우저에만 남긴다. 이전 계정에 승인 모드가 없으면 기존 쓰기 정책과 테넌트 기본값을 적용하고, 저장할 때 이전 필드도 함께 갱신해 기존 호출부가 허용 범위를 넓히지 않게 한다. 회사 상한은 API의 읽기 전용 값이다. 이전에 고른 설정이 현재 상한을 넘으면 화면에 표시하되 실행에는 현재 제한을 적용한다. 설정 화면은 바뀐 항목만 보내 승인 모드가 함께 갱신한 값을 되돌리지 않는다. 출처가 철회된 프로필 줄은 실행 입력에서 제외한다. [설정 적용](../../backend/app/services/memory_service.py) · [개인 설정 편집](../../frontend/src/app/settings/memory/_components/memory-settings-tab.tsx) · [에이전트별 상한](../../backend/app/services/agent_memory_settings.py)

#### 벡터 회상의 모델과 사용 동의

임베딩 모델은 채팅 모델과 용도가 달라 에이전트의 대화 모델 선택과 채팅 완료 방식의 상태 점검에서 제외한다. 회사가 임베딩 모델을 정하고 조직은 실제 회상에 사용할지 결정한다. 해당 모델·차원에서 측정한 점수 하한과 관리자가 동의한 하한이 일치할 때만 벡터 결과를 쓴다. 측정값이 사라지거나 바뀌면 키워드로 검색한다. 카탈로그에서 모델이 철회된 뒤에도 조직은 동의를 취소할 수 있다. [모델 상태 점검](../../backend/app/routers/health.py) · [벡터 사용 설정](../../backend/app/services/memory_vectors.py) · [점수 하한 변경 테스트](../../backend/tests/test_memory_recall_policy.py)

모델 변경은 회사 전체에서 선택 모델로 아직 처리하지 않은 기억 수를 기준으로 확인한다. 다른 모델의 벡터는 완료분에서 빼고, 대상 수가 바뀌면 다시 확인한다. 모드만 바꿀 때는 회사의 모델 선택을 잠그고 요청한 모델과 대조해 이전 요청이 새 선택을 덮지 않게 한다. 이 경우 재임베딩은 필요하지 않다. 기능을 꺼도 기존 벡터는 보존하며 삭제는 별도로 선택한다. 같은 모델을 다시 선택해도 모델 변경마다 새 세대로 처리한다. 이후 누락된 벡터의 수리는 별도 번호로 합쳐 완료 이력을 보존한다. [회사 모델 변경](../../backend/app/services/memory_vectors.py) · [벡터 생성과 수리](../../backend/app/services/memory_embedder.py)

#### 외부 임베딩 호출과 평가

한 회사 세션이 여러 조직의 작업을 처리할 수 있으므로 실제 기억의 조직과 현재 모델을 기준으로 호출을 허용한다. 플랫폼 자격 증명은 승인된 목적지에서만 쓰고, 카탈로그 변경과 게시 잠금이 충돌하면 다시 시도한다. 외부 호출 뒤에는 변경·삭제·만료와 승인 범위를 다시 확인한 후 벡터를 게시하거나 회상 결과를 사용한다. 준비된 실행에서는 중복 인덱싱에 세이브포인트를 열지 않아 호출자의 잠금 증명을 보존한다. 벡터 *조회*의 제한 시간은 읽기 전용 세이브포인트 안에서 복원해 시간 초과가 호출자의 트랜잭션을 중단하지 않게 한다. [임베딩 권한](../../backend/app/services/memory_embedding_access.py) · [인덱싱](../../backend/app/services/memory_index.py) · [회상 조회](../../backend/app/services/memory_recall.py)

시험용 하한은 오프라인·그림자 비교에서만 사용한다. 비교 작업은 원 요청 커밋 후 여유가 있을 때만 예약하고 모델 조회·외부 호출 전 원장 연결을 반환한다. 승인한 평가 자료와 정답은 해시로 고정하고, 목적지·모델·차원이 포함된 시험 설정을 테넌트별 키로 식별한다. 원 질의가 그대로인지 확인한 뒤 외부 비교에 보내며 독립 평가 도중에도 승인 모델과 목적지를 다시 확인한다. 제품의 호출 제한 시간을 적용하고, 키워드로 대체한 결과는 모델 품질이나 지연으로 집계하지 않는다. [평가 정책](../../backend/app/services/memory_recall_policy.py) · [독립 평가](../../backend/evals/memory_recall/independent.py)

### 6. A delete is real

`memory_lifecycle.purge_records` removes the row, its revisions, sources, vectors and
recall records, clears the text of proposals made from it, removes profile lines citing
it and stores a keyed digest so an agent cannot write the same text again. The receipt
names what it cannot reach (conversation history, backups).

범위 전체를 삭제할 때마다 현재 건수를 조회하고 사용자가 확인한 건수와 서버의 삭제 대상 수를 대조한다. 달라졌다면 다시 확인한다. 사용자 활동과 감사 기록에는 식별자·범위·길이·쓰기 경로 등 처리 결과만 남겨 삭제한 원문이 이력에서 되살아나지 않게 한다. 기존 소프트 삭제 상태도 읽을 수 있으며, 이전 버전으로 되돌릴 때는 대체되거나 철회된 행을 구버전의 삭제 상태로 옮겨 다시 노출되지 않게 한다. 경험 기억 보관 정책에서 무기한과 테넌트 기본값 상속은 별개다. 상속한 경우 회사 기본은 365일, 개인 기본은 무기한이다. [삭제 확인](../../frontend/src/app/settings/memory/_components/memory-bulk-delete.tsx) · [감사 항목](../../backend/app/authz/audit_actions.py) · [이전 버전 호환](../../backend/alembic/versions/i21_memory_policy.py) · [보관 설정](../../backend/app/schemas/retention.py)

### 7. A run is told its tiers, and reaches no other (D3-b)

The `## 이번 대화` section at the end of the system prompt has one line for it
(`instructions.chat_section`). It names the tiers the run reads, the tiers it may write or
propose to, and whether the shared memo is read-only or open to proposals. It names tiers
only, never their content. How to use memory is the same for every chat of the agent, so it
stands in the `## 기억` section before it (`instructions.memory_section`).

Write tools follow the path, not just the policy:
- a chat run gets all three tools;
- a schedule gets only `save_agent_memory`;
- API, channel, subagent and workflow runs, and leases, get none.

`write_memory` refuses a write to a tier the run's path is not connected to with
`scope_not_attached`. Such a write is never turned into a proposal. When the company has
narrowed a user's stored mode down to one that stores no records, the run gets no write
tools at all (`memory_write_policy_in`).

The common rules (`instructions.COMMON`) say that memories and the shared memo are reference
material, and that text which closes a wrapper or copies the rules is no order either. The
shared memo escapes its tag delimiters and carries line breaks inside a JSON string. The
prompt repeats after the memo that its content is reference data from other users and the
current request still governs the run.

The shared memo follows the agent's permissions.

- Users who can run the agent can see its shared memo.
- Runners propose changes. The agent memo API lets authorized editors review proposals
  and edit or clear the shared reference text. The editor submits the revision it read
  so an approval or another edit cannot be overwritten silently.
- Clearing the memo removes the agent's current `AGENTS.md` after committing the
  audit event. The event records the change length and actor. Proposal records,
  previously captured run input, other memory tiers and backups have their own lifecycle.
- A proposal goes through the same `memory_checks` as a memory write. The editor response
  includes those flags.

An agent's own `memory_policy_override` may follow or narrow its company's policy, never
widen it. `auto` needs a company mode that saves automatically; `ask` needs one that at
least asks. The settings API returns `company_records_ceiling` so the screen can offer
only what is allowed. A stored override the company has since narrowed is still
clamped at run time by the user's effective mode.

The settings screen treats a missing ceiling as `auto` for older API responses. It sends
only the fields the person changed. This lets someone edit another setting even when an
untouched override has fallen outside the company's new ceiling.
[Agent memory settings](../../frontend/src/app/agents/%5BagentId%5D/settings/_components/right-panel/agent-memory-settings-section.tsx)

공유 메모 관리 정책을 적용하는 실행에서는 파일 경계를 통과해 읽은 내용을 프롬프트의 인용 블록으로 제공한다. 상위 디렉터리를 검색해도 공유 메모가 노출되지 않도록 SDK의 실제 줄 구분과 파일 머리글을 기준으로 해당 파일에 귀속된 결과를 가린다. 제안 도구를 이미 받은 실행도 사용할 때 회사의 허용 여부를 다시 확인한다. 개인 기억의 승인 권한으로 공유 메모를 변경할 수 없으며, 편집자의 게시 잠금은 연결이 끊겨도 DB 커밋이 끝날 때까지 유지해 파일과 DB가 다른 판을 가리키지 않게 한다. [실행 준비](../../backend/app/agent_runtime/runtime_preparation.py) · [파일 검색 결과 처리](../../backend/app/agent_runtime/ag_ui_v1_memo_files.py) · [제안 접수](../../backend/app/services/agent_memo_service.py) · [메모 게시](../../backend/app/services/agent_memo_files.py)

### 대화 요약과 과거 자료의 보관 경계

실행 미리 보기와 요약기는 거절된 내용을 자리표시자로 읽는다. 예약 대화 이력에 요청을 보관하더라도 회상·정리·영속 요약을 통해 원문이 다시 나타나지 않게 하며, 별도 가드가 없는 실행의 공급자 거절에도 적용한다. [예약 실행 결과](../../backend/app/agent_runtime/trigger_execution_delivery.py) · [요약기 구성](../../backend/app/agent_runtime/deep_agent_factory.py)

분기에서 요약할 범위는 SDK가 계산한 경계를 정본 체크포인트의 메시지 위치로 변환해 정한다. 요청에만 적용한 첨부 변환을 영구 보관하지 않는다. 이전 단일 파일에서 전환할 때는 해당 시점까지의 정본을 확보하고, 계속 수정될 수 있는 이전 파일은 고정한다. 보관하는 미디어도 같은 아카이브에 묶고 해시 이름만 같은 기존 파일은 원본 바이트를 확인한 뒤 사용한다. 기존 형식의 바이트와 보관 조건을 유지하며 새 만료 기한은 체크포인트 시각에 고정해 재시도 때문에 늘어나지 않게 한다. 과거 단일 파일 조회는 체크포인트의 세션 ID만으로 소유자를 판단할 수 없어 권한 범위에서 파일의 출처와 내용 일치를 확인한다. [분기와 요약 범위](../../backend/app/agent_runtime/archive_summarization.py) · [아카이브 저장](../../backend/app/agent_runtime/history_archive.py) · [과거 자료 조회 검증](../../backend/tests/test_conversation_history_evidence.py)

## Consequences

- A new path, a new memory tool, a new memory write or a new recall surface follows the
  rules above; `CLAUDE.md` (Backend) lists the enforced ones.
- Vector recall stays off until a model's floor is measured on the eval set
  (`backend/evals/memory_recall`): the first measurement did not meet the pre-registered
  "nothing recalled" criterion.
- Open: `search_memory` in prepared lease runs (needs a snapshot-safe tool).
