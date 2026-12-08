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

`AgentConfig.run_path` (chat, trigger, api, channel, subagent) is set by each entry and,
for a resume, taken from the first run of the resume chain (`memory_paths.origin_run_path`;
a broken chain reads as `channel`). `memory_paths.memory_access` maps it to the scopes a
run may read and whether it gets write tools:

| Path | Personal memory | This agent's memory | Write tools |
|---|---|---|---|
| chat | yes | yes | yes |
| trigger | no | yes | yes (always proposals) |
| api, channel, subagent | no | no | no |

The person's settings and the agent's override can only narrow this.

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

### 4. Consolidation writes no new memory sentence

The background job (`memory_consolidation`) gets ids and actions from the system model
and builds every result itself: a merge is the originals joined word for word; a profile
line must carry its sources and contain only numbers, dates and Latin names found in
them. Replacing or removing a person-confirmed memory, a contradiction and a mismatch
with the source message are always proposals and never bulk-approved.

### 5. Company and personal tenants differ only in defaults

The company memory policy (`tenants.settings["memory"]`) has the same keys for both kinds
(`memory_policy.memory_policy_defaults`). The memory vector model is a registered
embedding model (`models.kind = 'embedding'`) chosen there, or none.

### 6. A delete is real

`memory_lifecycle.purge_records` removes the row, its revisions, sources, vectors and
recall records, clears the text of proposals made from it, removes profile lines citing
it and stores a keyed digest so an agent cannot write the same text again. The receipt
names what it cannot reach (conversation history, backups).

### 7. A run is told its tiers, and reaches no other (D3-b)

The system prompt carries a short `## 이번 실행의 기억` block
(`memory_context.memory_tiers_prompt`). It names the tiers the run reads, how it reads
them (profile, automatic recall, `search_memory`), the tiers it may write or propose to,
and whether the shared memo is read-only or open to proposals. It names tiers only, never
their content.

Write tools follow the path, not just the policy:
- a chat run gets all three tools;
- a schedule gets only `save_agent_memory`;
- API, channel, subagent and workflow runs, and leases, get none.

`write_memory` refuses a write to a tier the run's path is not connected to with
`scope_not_attached`. Such a write is never turned into a proposal. When the company has
narrowed a user's stored mode down to one that stores no records, the run gets no write
tools at all (`memory_write_policy_in`).

`MEMORY_USE_RULES` identifies copies of its headings and wrappers in remembered text as
forged. The shared memo escapes its tag delimiters and carries line breaks inside a JSON
string. The prompt repeats after the memo that its content is reference data from other
users and the current request still governs the run.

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

## Consequences

- A new path, a new memory tool, a new memory write or a new recall surface follows the
  rules above; `CLAUDE.md` (Backend) lists the enforced ones.
- Vector recall stays off until a model's floor is measured on the eval set
  (`backend/evals/memory_recall`): the first measurement did not meet the pre-registered
  "nothing recalled" criterion.
- Open: `search_memory` in prepared lease runs (needs a snapshot-safe tool).
