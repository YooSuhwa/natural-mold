# Moldy Architecture Map

<!-- project-current-source: migration=i100_agent_office_appearance; deepagents=0.7.43; ruff=0.16.5; refreshed=2026-12-06 -->

> Last updated: 2026-09-10
> Source basis: current tracked repository source, recent runtime commits, and
> the files under `backend/app/`,
> `frontend/src/`, and `frontend/e2e/`.

Moldy is a multi-user no-code AI agent builder. The current codebase is no
longer an M1/M2 migration plan: it runs on `deepagents.create_deep_agent`, uses
LangGraph `AsyncPostgresSaver`, has JWT + HttpOnly cookie auth, and includes
marketplace, memory, Agent API, audit, generated artifacts, subagents, and
schedule productization.

## Current Snapshot

| Area | Current source state |
|------|----------------------|
| Backend | FastAPI app factory in `backend/app/main.py` and async SQLAlchemy services |
| Frontend | Next.js 16.2.2 + React 19.2.4 App Router, `next-intl`, TanStack Query, Jotai |
| Runtime | LangChain 1.x + LangGraph 1.2.24 + `deepagents>=0.7.43,<0.8` (lock: 0.7.43) |
| Database | PostgreSQL 16, Alembic head `i100_agent_office_appearance` |
| Auth | ADR-016 JWT HS256, HttpOnly cookies, CSRF double-submit, refresh rotation, `super_user` |
| Credentials | Cipher V2 and system/user credential separation |
| Marketplace | Catalog, install, update, uninstall, publish, ACL, moderation/listing, k-skill importer |
| Latest major feature | Versioned runtime policy with immutable conversation snapshots and run provenance |
| Selected-text side chat | M77 parent/side conversation link; separate run and Jotai scope; selected excerpts use authorized, frozen resource context, with explicit promotion into the main composer |

## System Overview

```
Frontend (Next.js App Router)
  app routes -> components -> lib/api + lib/hooks + lib/stores
       | HTTP, fetch-event-source SSE
       v
Backend (FastAPI)
  routers -> services -> models/schemas
       |              |
       |              +-> SQLAlchemy async session -> PostgreSQL 16
       |
       +-> agent_runtime
             runtime_config -> runtime_component_builder -> create_deep_agent
             agent_stream_runner -> streaming -> SSE + message_events
             langgraph_agent_stream_runner -> Agent Streaming Protocol BFF
             checkpointer -> LangGraph AsyncPostgresSaver
```

## Backend Composition

### App Startup

`backend/app/main.py` owns process-level setup:

- production safety checks for secrets, cookies, CORS, and first-user-admin
- default model/template seeding
- local E2E user seeding outside production
- default marketplace skill seeding
- system credential bootstrap from environment in non-production
- LangGraph checkpointer initialization
- hook registration and spend writer startup
- continuously monitored scheduler leadership via a Postgres advisory lock, with
  automatic takeover and shared trigger reconciliation across backend processes
- recurring jobs for credential rotation, model/MCP health, model catalog updates,
  EventBroker GC, refresh-token GC, and skill runtime cleanup

### Router Surface

`backend/app/routers/` is split by resource and workflow:

| Router group | Purpose |
|--------------|---------|
| `auth`, `credentials`, `system_llm_settings` | login/session, user/system credentials, operator model slots |
| `agents`, `builder`, `assistant` | agent CRUD, conversational builder, assistant panel |
| `conversations` facade | includes `conversation_crud`, `conversation_messages`, `conversation_branches`, `conversation_files`, `conversation_traces` |
| `tools`, `mcp`, `skills`, `models`, `templates` | resource catalogs and settings |
| `marketplace` | item list/detail, install/update/uninstall, publish/version/ACL/admin listing |
| `memory`, `artifacts`, `shares`, `feedback` | memory controls, generated file library, public shares, feedback |
| `triggers`, `usage`, `audit`, `health`, `uploads` | schedules, spend/usage, audit log, health and uploads |
| `agent_api`, `agent_runtime_api` | external `/v1` Agent API and runtime compatibility endpoints |

### Service Layer

The backend keeps the Router -> Service -> Model direction:

- `agent_invocation_service.py` builds `AgentConfig` for chat, trigger, and API
  sources, including identity resolution, credential subject, fallback chain,
  tool config, skill descriptors, and subagent config.
- `conversation_stream_service.py`, `conversation_branch_service.py`,
  `conversation_file_service.py`, and `conversation_audit_service.py` hold the
  post-`243b5db` conversation responsibilities that used to sit in one router.
- `marketplace/*_service.py` handles resource visibility, installation,
  publish/version snapshots, credential requirements, redaction, and k-skill import.
- `memory_service.py` resolves user/agent memory policies and stores records or
  approval proposals.
- `artifact_service.py` and `artifact_storage.py` persist generated file metadata
  and local artifact bytes introduced by `m59_conversation_artifacts`.

## Agent Runtime

`backend/app/agent_runtime/executor.py` is now a compatibility facade. Commit
`e2178d6` split the implementation into focused modules:

| Module | Responsibility |
|--------|----------------|
| `runtime_config.py` | `AgentConfig`, `RuntimeComponents`, data root |
| `runtime_component_builder.py` | model candidates, fallback/retry middleware, tools, skills, memory, permissions, subagents |
| `agent_stream_runner.py` | streaming/invoke execution, hooks, Langfuse context |
| `langgraph_agent_stream_runner.py` | LangGraph v3 protocol execution and resume runs |
| `mcp_tool_loader.py` | MCP runtime tool loading and error stubs |
| `skill_executor.py` | `execute_in_skill`, shell var expansion, subprocess timeout |
| `streaming.py` | LangGraph events -> internal SSE events, usage, traces, artifacts |
| `langgraph_streaming.py` | LangGraph v3 events -> Agent Streaming Protocol events, broker, trace persistence, side effects |
| `checkpointer.py` | global `AsyncPostgresSaver` lifecycle |
| `model_factory.py` | provider-specific chat model construction and quirks |
| `middleware_registry.py` | 22 middleware catalog and explicit/provider middleware split |
| `subagents.py` | parent/child agent delegation config |

### Middleware assembly

`agent_runtime/runtime/middleware_slots.py` places the app's input middleware
for ordinary and prepared roots. Delegated dispatch wraps the app's configured
middleware. Steer stages the next input before attachment projection. The input
guardrail can then inspect the expanded blocks. The goal restriction runs before
app tool handlers that may execute directly. Recovery receipts wrap only calls that
passed the connection and guardrail checks. Archiving uses Deep Agents' native
summarization slot by middleware name.

Prepared children resolve string models through LangChain's public
`init_chat_model` with Deep Agents' provider profiles. The installed Deep Agents
factory exposes a public root factory and accepts compiled children. It currently
does not expose the declarative child-stack builder that is needed before compile
to attach lease guards, project the allowed tools and validate output variants.
The prepared-child tests compare against the installed declarative stack.

The remaining internal calls are catalogued in `agent_runtime/deepagents_private.py`.
For graph and harness assembly, migrate as the upstream child builder exposes
the filesystem binding, profile, middleware exclusions and tool descriptions.
Replace the two approval helpers together after proving filesystem and inherited
interrupt rules match. For file and inline media handling, use provider/SDK
formats with fixtures for permission failures, URL rewrites and summary replay.
The boundary test catches installed signature changes while these paths migrate.

### Chat Flow

Legacy SSE path:

```
POST /api/conversations/{id}/messages
  -> conversation_messages router validates ownership + CSRF
  -> agent_invocation_service.build_agent_config_for_conversation()
  -> agent_stream_runner.execute_agent_stream()
  -> runtime_component_builder._prepare_agent()
  -> create_deep_agent(...)
  -> streaming.stream_agent_response()
  -> SSE to frontend + message_events/message_event_chunks persistence
```

Feature-flagged LangGraph v3 path:

```
Frontend @langchain/react useStream
  -> POST /api/conversations/{cid}/langgraph/threads/{tid}/commands
  -> conversation_agent_protocol validates auth/ownership + CSRF
  -> run.start or input.respond creates ConversationRun
  -> conversation_run_worker executes langgraph_agent_stream_runner
  -> langgraph_streaming emits Agent Streaming Protocol events
  -> EventBroker live stream + message_events protocol trace persistence
  -> /stream/events returns SDK-compatible SSE subscriptions
```

The v3 stream routes have two attach modes. Content channels attach to the
active run broker or replay stored protocol events. Lifecycle/input subscriptions
use a thread-level stream that survives HITL resume and broker replacement,
replays persisted events, and throttles idle DB replay polling.

SDK compatibility routes also exist at the top level where the LangGraph JS SDK
expects them, including `POST /threads/{thread_id}/history` and
`POST /threads/{thread_id}/runs/{run_id}/cancel`. These routes still resolve
Moldy conversation ownership before touching LangGraph state.

Runtime details:

- model fallback chain is resolved before the runtime, then applied through
  `ModelFallbackMiddleware` and retry middleware;
- temporal grounding tools are always appended (`current_datetime`,
  `resolve_relative_date`);
- skill-declared tool dependencies are auto-injected;
- memory tools are added only when the effective memory write policy allows it, and
  only for the tiers the run path is connected to (a schedule gets `save_agent_memory`
  only); the prompt's `## 이번 실행의 기억` block names those tiers (ADR-025 §7);
- trigger mode uses non-streaming invoke and disables `ask_user`/HiTL interrupts; an
  independent job (user- or agent-started) gets no `ask_user` either, because nobody
  types into its hidden conversation;
- the summarizer reads what a guardrail or the model provider refused as its placeholder
  (`viewer_copy`) on every run: behind the guardrail when one applies, otherwise through
  `RefusalCopySummarizationMiddleware` (`refusal_copy_stack`);
- chat and Agent API sources carry identity metadata for credential resolution
  and audit/hooks;
- LangGraph v3 `messages` events keep the SDK wire shape `[payload, metadata]`
  instead of flattening metadata into the payload. Legacy SSE/AG-UI projections
  unwrap that shape at their own boundary.

Runtime-policy ownership is split deliberately: an agent's `runtime_policy` is
mutable configuration for future conversations, while a conversation owns the
immutable effective snapshot used by every subsequent execution. Normal durable
`ConversationRun` rows copy the snapshot version/hash/source for resume audit;
Agent API and trigger paths resolve the same conversation snapshot. See
[ADR-022](design-docs/adr-022-runtime-policy-lifecycle.md) for lifecycle,
compatibility, rollback, and security boundaries.

### Skills and Filesystem

The current skill runtime is selected-skill based, not a broad `/skills/` mount:

- `build_skill_runtime_context()` creates per-thread runtime skill exposure under
  `/runtime/{thread_id}/.../skills/`.
- `resolve_runtime_credentials()` maps skill credential requirements to runtime
  environment variables.
- `build_filesystem_permissions()` constrains Deep Agents filesystem access by
  thread, agent, user, selected skill slugs, and subagent runtime name.
- `execute_in_skill` remains Python-script allowlisted with timeout and output
  directory controls.
- generated user-visible files must be written under
  `/conversations/{thread_id}/...` and are recorded as conversation artifacts.

## Data Model Groups

Alembic head is `i100_agent_office_appearance`. The ORM groups tables as follows:

| Group | Tables / models |
|-------|-----------------|
| Identity/auth | `users`, `refresh_tokens` |
| Agents | `agents`, `agent_tools`, `agent_skills`, `agent_mcp_tools`, `agent_subagents`, `models`, `templates` |
| Runtime/chat | `conversations`, LangGraph checkpoint tables, `message_events`, `message_event_chunks`, `message_attachments`, `message_feedback`, `conversation_artifacts`, `artifact_versions` |
| External API | `agent_deployments`, `agent_api_keys`, `agent_api_key_deployments`, `agent_api_threads`, `agent_api_runs` |
| Scheduling | `agent_triggers`, `agent_trigger_runs` |
| Resources | `tools`, `skills`, `mcp_servers`, `mcp_tools`, marketplace item/version/ACL/installation/publication/binding tables |
| Credentials | `credentials`, `credential_defaults`, `credential_audit_logs` |
| Memory | `user_memory_settings`, `agent_memory_settings`, `memory_records`, `memory_proposals` |
| Observability/usage | `token_usages`, daily spend rollups, `health_check_history`, `audit_events` |
| Settings | `system_llm_settings` |

There is no standalone `messages` ORM model in the current source. Conversation
message state is reconstructed from LangGraph checkpoints and persisted event
traces; `message_events` and chunk rows support streaming resume, traces, share
rendering, and artifact linkage.

## Marketplace

ADR-017's Skill foundation now also supports MCP and Agent resources:

- marketplace tables landed in M40, skill lineage in M41, `agent_skills.config`
  in M42, skill credential bindings in M43, relative storage in M44;
- catalog list/detail/version APIs are implemented;
- install/update/uninstall flows copy immutable version snapshots into the
  user's installed skills, MCP servers, or agent blueprints;
- publish flows snapshot user skills/MCP templates/agent specs, perform secret scan, manage ACL, and
  create immutable versions;
- super_user admin actions can toggle listing and disable items;
- k-skill import and requirement mapping exist in `backend/app/marketplace/`;
- frontend marketplace routes include catalog, item detail, and admin moderation.
- MCP template handling lives in `marketplace/mcp_server.py` and `install/mcp.py`;
  Agent snapshots and blueprint installation live in `agent_spec.py` and
  `install/agent_blueprint.py`. The shared publish/install wizards support all three types.

Tool marketplace remains out of scope. Runtime tools are still seeded or defined
through code/registry and attached to agents, MCP servers, or skills.

## Frontend Map

`frontend/src/app/` includes product surfaces for:

- auth: `/login`, `/register`
- agents: list/detail, chat, settings, visual settings, manual/template/conversational creation
- chat traces: `/agents/[agentId]/conversations/[conversationId]/traces`
- resources: `/tools`, `/skills`, `/mcp-servers`, `/credentials`, `/models`
- marketplace: `/marketplace`, detail pages, `/settings/marketplace-admin`
- settings: system credentials, system LLM, Agent API, memory, schedules, audit,
  security, usage, artifacts, appearance
- shared conversations: `/shared/[shareId]`
- artifact library: `/artifacts`

State flow:

```
lib/api/* -> lib/hooks/* (TanStack Query) -> components/app routes
lib/stores/* (Jotai) for chat rail, artifacts, sidebar, local UI state
lib/sse/* and lib/chat/use-chat-runtime.ts for legacy streaming and resume
lib/ag-ui/* for the default AG-UI 1.0 transport in ordinary and side chat
lib/chat/langgraph-runtime/* for the LangGraph v3 transport
```

The LangGraph v3 frontend transport path is selected with
`NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3`. This switch does not select or override
the effective runtime policy. `useMoldyLangGraphStream` owns a single
`@langchain/react` stream per conversation/thread, bridges root messages into
assistant-ui with `useExternalStoreRuntime`, keeps the raw stream available for
DeepAgents selectors, and routes HITL resume through `stream.respond`.

Moldy uses `@assistant-ui/react` 0.15.38. The `ag_ui` chat runtime uses
`@assistant-ui/react-ag-ui` 0.1.13 and `@ag-ui/client` 1.0.5. Migration
`i51_ag_ui_commands` binds public run IDs to executions and queued inputs. M73~M76
persist queued inputs, run metrics, MCP Apps provenance and pinned summaries.
A message sent while a run works waits in the queue by default. "Apply now" gives it to the
running run at its next model call when the `chat.steer` feature setting allows it (operator
stop, company, organization; `app/feature_settings.py`); otherwise it cancels and restarts
the run. An instruction sent during an approval is held and applied by the resumed run.
With `CHAT_STEER_ATTACHMENTS_ENABLED` (default off) an instruction may carry uploads and
resource references (`app/services/steer_inputs.py`, migration `i61_steer_attachments`),
handled as a run's own input is: on acceptance the uploads must be the sender's and are
linked to the conversation, the image description destination is frozen and references are
resolved and frozen; when the run takes it, references are authorized again and become the
same untrusted context message a run's input gets (a reference that can no longer be read
is left out with a note), attachments become the light references the attachment
middleware expands for each model call (images described for a text-only model as at a
run's start), and the uploads are linked to the instruction's message. A completed model
call confirms delivery only when it sees the stable instruction ID, the instruction text,
the entire attachment projection when present, and the staged reference context when
present. An unavailable resource can be represented by a note, just as it is on run start.
An instruction the
run did not take becomes the next run's input with the same uploads, references and image
admission. A run worker that reads the switch as off, or a run without the attachment
middleware, does not take such an instruction, nor any after it, so it reaches the next run
with its files instead of without them (`claim_steers_for_model`; rollout and emergency stop
in `docs/operator-setup.md` 10).
`ScopedOffloadBackend` already subclasses CompositeBackend for scoped offloads;
general StoreBackend-backed memory and async subagent execution remain separate work.

### Where a chat run executes

The API accepts input and delivers results. With `CHAT_RUN_EXECUTION=worker` it can
hand each run or firing to a separate worker. Ordinary chat uses `conversation.run`,
protected web turns use `conversation.run@v2` or `conversation.run@v3` according to
the pinned detector. Room assignments and resumes use `conversation.room.run@v1`
when their policy is off, `conversation.room.run@v2` for protected turns pinned to
the legacy detector, and `conversation.room.run@v3` for the current detector.
Room product text accepted by the previous release keeps its `conversation.room.run@v4` job.
Existing runs on the v5 control contract keep `conversation.room.run@v5`.
New physical Room text runs use `conversation.room.run@v6` across all policy modes. The accepting
process pins this version when it binds the input to the run. Both API and worker execution
use that pin when deciding whether to accept an answer or a supplemental instruction.
These job types use the same chat executor. Scheduled firings use `trigger.run` and
Agent API calls use `agent_api.run`.

Compose starts the `run-worker` service by default. For a native install start it with
`python -m app.jobs.worker --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,trigger.run,agent_api.run`.
Its concurrency is set by `CHAT_RUN_WORKER_CONCURRENCY`. Workflow and memory jobs use
the general worker's slots.

At admission, the API checks for a recent worker heartbeat that advertises the required
type. If none is available, the accepting process can start the run. Once a Room or
protected web job has been issued, it waits for a compatible worker even during a
worker outage. An ordinary chat job can return to the API when its lease expires and
its last worker is gone. Agent-started background tasks and their resumes always wait
for a run worker. Run workers use the same authorization service and spend writer as
the API. The process executing a run observes cancellation on the run row.

| Path | Executes in |
| --- | --- |
| Default chat (AG-UI): new and queued messages, goal follow-ups | worker by default |
| Default chat (AG-UI): approval resume, edit, regenerate | worker by default |
| Room assignment or resume | Room-capable run worker when available at admission, otherwise the accepting API |
| Agent Protocol (v3): queued messages and direct messages (`run.start` without a checkpoint) | worker by default |
| Agent Protocol (v3): edit, regenerate (`run.start` with a checkpoint), interrupt answers (`input.respond`) | worker by default |
| Approval inbox decisions, expired approvals, a finished workflow that a chat waits for | recorded by the API (a request or the leader's sweep), resumed run executes in a worker by default |
| Legacy send / start / edit / regenerate / resume routes and their reattachment | worker by default; a resume of a trace that has no run row stays in the accepting process |
| Agent-started background tasks, their follow-ups and approval resumes | run worker only |
| Scheduled triggers and "run now" | worker by default |
| Agent API blocking calls (`/v1/runs/wait`, thread wait, the compatible blocking endpoints) | worker by default |
| Agent API streaming calls (`/v1/runs/stream`, thread stream, the compatible streams) | worker by default |
| Workflow agent steps | the workflow job worker that runs the step (`workflow.run`); a step's approved tool call resumes as a chat run (row above) |
| Builder, Assistant | accepting API process (out of scope) |

How each moved path was verified, and why the rest stays where it is. The verification
reports themselves are kept with the release records, outside the repository; the commit
is where to start reading.

| Path | Moved in | Verified on PostgreSQL with separate API and run worker processes |
| --- | --- | --- |
| Default chat (AG-UI) new and queued messages, goal follow-ups | `60676919f` | stage 3 (first slice), stage 3b |
| Scheduled triggers and "run now" | `3037c9ab8` | stage 3b (no repeated external call on a worker re-claim) |
| Agent API blocking calls | `4842a3cb5` | stage 3b (no empty success, approval request kept) |
| v3 direct messages without a checkpoint | `8d3033cff` | stage 3b |
| v3 edit, regenerate and interrupt answers; approval inbox resumes | `6f2e81092` | stage 3d, stage 3g |
| Legacy send / start / edit / regenerate / resume and reattachment | `17833e16a` | stage 3d, stage 3g |
| Agent API streaming calls | `013123194` | stage 3d, stage 3h (CPU measured; the worker default accepts it, `ccc35f267`) |
| Agent-started background tasks | `cd2ad30e1` | stage 4b, stage 4d (SIGKILL hand-over, one result per task) |

Not moved, on purpose:

- **Builder and Assistant.** Out of the first scope. Moving them waits for the measure in
  plan section 12, decision 8: a p95 above 60 seconds, or their share of API CPU and
  connections, is the trigger to reconsider.
- **A legacy resume of a trace that has no run row.** There is no parent run to rebuild
  the job from, so it stays in the accepting process. No move is planned; such traces only
  exist from before run rows.
- **The first execution of a workflow agent step.** The workflow job worker
  (`workflow.run`) runs it by design; only a resume after an approved tool call becomes a
  chat run and goes to a run worker.

Handover recovery for eligible chats defaults to `CHAT_RUN_RECOVERY_ENABLED=true`.
Set it to `false` to stop enrolling chats and let the general sweep close abandoned
enrolled runs with `recovery_disabled`. Execution defaults to `CHAT_RUN_EXECUTION=worker` across the supported routes.
Set `CHAT_RUN_EXECUTION=api` to accept and execute new runs in the API process.
The worker default accepts the measured PostgreSQL CPU overhead for streaming Agent API calls.

Stored commands (`backend/app/conversation_runs/commands.py`). A plain message is stored
as it is. An edit, a regeneration and an interrupt answer start from a checkpoint and
from what the client sent, so the accepting transaction seals what was sent (bound to
the tenant, organization, user, conversation, run, source, parent run and checkpoint) and
stores it with the run as a claimed input; the job names the run and that input. The
process that starts the run opens the command, authorizes the run again and rebuilds the
fork input or the answer from the checkpoint. Tool arguments the client only saw masked
are stored masked and restored from the checkpoint at that point. A command that no
longer matches (the answered run stopped waiting, the blob belongs to another run) fails
the run with `run_command_unavailable`. The sealed command is discarded when its run
ends, and it is not a queue item. Every way of answering an interrupt goes through the
same acceptance: the chat, the approval inbox, the expiry sweep and the sweep that
resumes a chat once the workflow it started has ended record the decision in an API
process and hand the resumed run to a worker.

Legacy SSE routes mark new runs with `protocol: "sse"` in both execution modes.
Their existing message, fork and interrupt formats apply when a worker rebuilds the input.
The accepting API follows committed frames for a handed-off run. A client can also attach
through a different API while the original API executes a run. The reader checks access
and reads the run state and incremental journal in one database snapshot. For an ordinary
conversation of the reader that is one statement: the reader's right (its account, both
memberships, the organization and company, the conversation's scope) is a predicate
evaluated beside the events (`conversation_read_predicate`). When it is false nothing of
that read is delivered unless the full check allows it; a background child and a published
context always take the full check. It returns
frames after `Last-Event-ID`, including when a live cursor has reached the original
client ahead of the committed journal. A stale run, or one that ended without any stored
frames, produces the existing `stale` frame. A run whose response follows the journal
stores its opening event at once and later events on the commit interval (0.2 s), and a
worker flushes a partial batch even when the model pauses between tokens.

Agent API streams. The request sends its opening frame while it waits for a worker.
The worker stores a start marker, text, tool updates, blocked interrupts and a closing
frame. It flushes the first text immediately, then flushes when a batch reaches 32 frames
or its quarter-second timer expires. Frame IDs include the job attempt. On success the
tail and closing frame commit with the successful run. The reader joins the current key, deployment, account and
membership grants to each journal read. It checks the returned grant and refreshes the
external deployment decision before releasing that batch through the protocol adapter.
While the job is still queued, the same grant can be checked without reading the journal. It waits up to fifteen seconds for a missing closing frame after a
terminal transition and reports an error for a lost stream. A replacement worker settles
an orphaned execution without starting another model request. Stored frames use the
trace store's secret masking and follow the conversation's retention. Caller
disconnection and permission revocation request cancellation, including before the first
response frame.

A command that waits for a worker was accepted against the branch as it is: switching
the branch or rewriting the thread state is refused until the run has started
(`AG_UI_BRANCH_IN_USE`). When the worker refuses a stored interrupt answer, whatever
waits for that decision (a schedule, an API run, a workflow step) is settled as failed,
as it is when a started resume fails.

Acceptance. A job is issued in the transaction that accepts the work and carries stored
references only. A queued input acquires its job at promotion. An AG-UI edit, regeneration
or approval resume acquires its job in the transaction that seals the command and binds
the run. A direct Agent Protocol message stores its input with the run and acquires its
job at the end of that transaction, after the last step that uses the execution proof
(issuing a job opens a savepoint); an Agent Protocol edit, regeneration or interrupt
answer and the legacy routes do the same with their stored message or sealed command. An
Agent API call, blocking or streaming, commits the run row, its
execution envelope and the job together; the job names the run, and the worker reloads the
key, deployment, conversation and thread and builds the configuration through the same
authorizing path, authorizing the key and the deployment once. Both execution modes validate the configuration before opening the HTTP stream.
A configuration error at admission returns its HTTP status. The worker reloads the
configuration under its own authorization when it starts. A trigger firing is recorded as a job that names the trigger; the worker
claims, materializes, invokes and delivers it.
After a worker finishes a chat run, any next pending input stays in the inbox until an API
promotes it. The leader checks every five seconds. During a rolling change the API that
wins the promotion chooses its execution mode. Existing jobs can finish on their original
workers.

No worker to take it. A chat run whose job nobody can take goes back to the accepting
process (above): the API's queue recovery starts a stored message or command itself. A
legacy SSE response keeps following and delivers what that API then stores. A request
that waits for a job ("run now", a blocking or streaming Agent API call) checks that a
worker for its job type is still alive; when none is and the job was never claimed, the
request takes the job back, authorizes the run again and executes the work itself. A
scheduled firing that no worker took within the stale threshold
(`CHAT_RUN_STALE_AFTER_SECONDS`) is skipped when it is finally claimed, as the scheduler
skips a firing it missed: a backlog of old firings never runs one after another. A
blocking Agent API run that waits for a free worker slot is left alone by the stale sweep
while a worker can still take its job. Run jobs cannot be canceled through the jobs API;
the run is stopped instead.

PostgreSQL supplies the queue clock for immediate jobs, leases, retry delays and worker
heartbeats. A worker measures its own lease timer with a monotonic clock. Older workers in
a mixed rollout can still write timestamps from their host clocks until upgraded; previously
written timestamps keep their original deadlines.

Liveness. The stale sweep runs on the scheduler leader and protects only the tasks of its
own process, so every run renews its own liveness mark (`heartbeat_at`) wherever it
executes: a chat run, and a trigger or Agent API run executed directly by an API process
or by a run worker. The renewal is made only by the process that still owns the run, next
to its cancellation check, and a check that loses its database connection is retried on a
fresh session. A run that is stopped (by the user, or by a worker shutting down) ends its
job at once and the job reports the run as it ended.

Thresholds. Three clocks decide that a run was abandoned, and they do not shorten each
other:

| Run | Abandoned after | Who acts |
| --- | --- | --- |
| Enrolled chat (a direct API chat with a recovery owner, `CHAT_RUN_RECOVERY_ENABLED`) | `CHAT_RUN_RECOVERY_STALE_AFTER_SECONDS` (75) without a heartbeat | the leader's recovery sweep, every `CHAT_RUN_RECOVERY_SWEEP_INTERVAL_SECONDS` (15): another API process takes the run over under its owner fence |
| Any other run in an API process, a prepared run | `CHAT_RUN_STALE_AFTER_SECONDS` (300) | the leader's stale sweep, every `CHAT_RUN_STALE_SWEEP_INTERVAL_SECONDS` (60): the run ends as `stale` |
| A run whose job a worker holds | the job lease (`CHAT_RUN_JOB_LEASE_SECONDS`, 90) | the worker that claims the job next |

An enrolled chat beats within a third of its threshold. The lateness a scheduled firing
may have when a worker finally claims it stays the general threshold.

Lost database connection. A scheduler leadership check runs beside the serving lifetime.
When it cannot reach the database it proves nothing about leadership: the local scheduler
is fenced, the lock connection is dropped, and the next round tries again; the API keeps
serving. A checkpointer connection is verified when it is taken from the pool, so one the
database or the network closed while idle is replaced before a statement uses it. A
statement that was already sent is not repeated: whether a write was applied, or a model
or tool call was made, is never guessed.

Starting over. Two guarantees are separate. Committed answers and usage are recorded once
(the run's owner generation fences every store). External calls are a different matter: a
chat run enrolled for recovery may send its model request again after its worker died. A
trigger firing and an Agent API run are therefore started at most once: a second claim
starts work that never began and otherwise only reports what the first worker left, and
the queue never retries a failed execution. A run that began and was lost is closed by
the run's stale sweep. The first trigger claim records the firing's run ID on the job before executing
anything. All claims use that ID under the trigger lock. An older worker's recorded run
ID remains valid. If an older worker died without recording a reference, the reclaim
ends with `trigger_firing_uncertain` so an operator can reconcile its effects.

Waiting and waking (`backend/app/jobs/wake.py`, `conversation_runs/lifecycle.py`). A
writer announces a key (a conversation, a run, a job, the job queue) with `pg_notify` in
its own transaction, so the wake is sent at commit and reaches every API and worker
process. Each listener uses one dedicated PostgreSQL connection in addition to the
application pool. Committed savepoints contribute their keys to a single notification
statement in the outer transaction. A wake carries a key and never
data: the reader answers it by reading again through its own authorized query, and it
also wakes on a timer, so a wake that never arrives (the listener dropped, a pooler that
does not forward `LISTEN`) costs latency and nothing else. `wait_run` reads the run row
until it has ended; `wait_job` does the same for a job. The AG-UI committed read, the
Agent Protocol thread replay and the job worker's claim use it instead of short polling.
A blocking Agent API call waits up to `AGENT_API_WAIT_SECONDS` (300); past it a native
endpoint answers with the run as it stands, in the shape of `GET /runs/{id}`. The
compatible endpoints cannot be read later, so an unfinished run is `504
AGENT_API_RUN_TIMEOUT` and a stopped one `409 AGENT_API_RUN_CANCELED`, never an empty
answer. The listener counts as up only while its own notification comes back to it, so a
pooler that swallows `LISTEN` leaves the readers on their short timers. The audit event of
a worker-run blocking call is written by the waiting request: a call whose wait time is up
is recorded as accepted and still running, and its later outcome is on the run, not in the
audit log.

Internal interface. The names are where the rest of the app enters this structure.

| Function | Responsibility | Today |
| --- | --- | --- |
| `post_to_inbox` | Record an input for a conversation; the conversation's state decides between a new run, the running one and holding it for after an approval | `conversation_runs/inbox.post_to_inbox`, called by the steer route, the AG-UI and v3 command persistence, the chat handoff and conversation messages; it writes `conversation_run_queue_service.enqueue_input` (next-run inputs) or `conversation_run_steers` (inputs for the running run). Goal follow-ups still enqueue their input directly (`conversation_goal_worker`) |
| `create_run(target, input, strategy)` | Store the run and its job in one transaction; `reject`, `enqueue` or `interrupt` when a run is active | queue promotion (`dispatch_next_for_conversation`), AG-UI command admission (`ag_ui_submission`), the direct Agent Protocol start, `agent_api/run_acceptance.create_run_row`, `conversation_runs/triggers` |
| `cancel_run` | Write the cancel request to the run row; the executing process cleans up and records the end | `conversation_run_service.request_cancel_run`, the one function every cancel path calls |
| `wait_run` | Read the final state; woken by commits, confirmed by reading | `conversation_runs/lifecycle.wait_run` |
| `conversation_status` | `idle`, `busy`, `interrupted`, `error` from runs and approval requests | `conversation_runs/status.conversation_status` |

The company's concurrent-run limit (`tenants.limits.concurrent_run_limit`) counts every
active run of the company, whatever accepted it: chat, Agent API and trigger runs are all
created through the same admission, and a run that waits for a worker holds its slot.
On PostgreSQL, admissions for a capped company take a transaction-scoped advisory lock
before counting. A competing admission sees the first transaction’s commit or rollback.
This guarantee applies once all processes accepting runs use that lock.

The PostgreSQL suite covers claim rollback and retries. Multi-process Chromium checks
exercise AG-UI delivery, approval and reconnection across API replicas. Worker processes
recheck authorization before execution and write usage against the original run.

### Conversation inbox

Every input to a conversation is recorded by one function, `post_to_inbox`
(`backend/app/conversation_runs/inbox.py`). The caller never runs the agent; it commits,
and the queue dispatch starts whatever became a next-run input.

| Source | Sent by | Stored as |
|---|---|---|
| `user_message` | the user, for the next run | `conversation_run_inputs` (`source="chat"`) |
| `user_steer` | the user, for the working run | `conversation_run_steers` |
| `subagent_result`, `parent_instruction`, `conversation_message`, `conversation_reply` | an agent | either table, by what the target conversation is doing |

An agent's input goes to the target's working run (taken at its next model call), is
held for the run that resumes a pending approval, or becomes a next-run input when the
conversation is idle or its last run failed. A run takes it only if it was accepted with
`chat.inbox_delivery` captured; otherwise the input waits for the next run. An input a run
never took becomes the next-run input it would have been had the conversation been idle,
with its source and sender. Where a user's instruction is left for the user to review (an
approval that ended undecided, another run starting instead of the resume), an agent's
input is queued instead: nobody would resend it. A goal's watermarks and its "the owner
sent something" checks count only what the user typed.

- **Once.** `(conversation, source, delivery_key)` is unique in both tables; a repeated
  delivery returns the row already stored, wherever it has moved since.
- **Labelled.** The stored text starts by saying the user did not write it and who did
  (`labels.py`); the sender's words are escaped. A subagent's result uses the task
  notification format (task id, agent name, status, result).
- **Same owner.** The target and the sender belong to one user in one organization, and
  that user may still run the target's agent. A parent's follow-up reaches only the hidden
  conversation of a job that parent started; nothing else enters a job's conversation.
- **Bounded.** A conversation starts at most `INBOX_AUTO_RUN_LIMIT` runs in a row (and
  spends at most `INBOX_AUTO_RUN_COST_LIMIT`) without anything typed by its user. Past
  that an agent's input waits; the next run the user starts clears the count.
- **Rollout.** `INBOX_AGENT_SOURCES_ENABLED` is on by default. Name it `false` while
  servers of a version that cannot read these rows are still running, and remove it once
  every API and worker process is on this version (`docs/operator-setup.md` 9.2). Named
  `false` it is also the emergency stop for new agent entries.

`GET /api/conversations/{id}/inbox` reads both tables as one list: what the working run is
given first, then the inputs for later runs. The queue and steer endpoints keep their
shapes; a steer receipt now carries its `source`.

### Background subagents

An agent can start a connected subagent in the background and answer the user while it
works (`backend/app/async_tasks/`). The five tools carry the names, arguments and status
words of the deepagents async subagent tools (`start_async_task`, `check_async_task`,
`update_async_task`, `cancel_async_task`, `list_async_tasks`); storage and execution are
Moldy's.

- **Record.** A task is an `independent_chat_jobs` row, the same record as work the user
  starts from the chat screen; `origin` says who started it. An agent's task takes its
  request id from the parent run and the tool call, so a repeated call is the same task.
- **Who may start.** Only the root run of an ordinary chat conversation (not a side chat,
  an Agent API call, a trigger, or another task's conversation), and only for subagents
  the agent's editor listed in `runtime_policy.async_subagents`. The company and the
  organization allow it with `agents.async_subagents` on their Features screens; a user
  starting such work from the chat screen also needs `agents.async_subagents.user_started`.
  The installation offers it by default and stops it with
  `INDEPENDENT_CHAT_JOBS_ENABLED=false` or `INBOX_AGENT_SOURCES_ENABLED=false`. It does
  not depend on work notices. A subagent never gets the tools. A background task needs
  a prepared execution lease. The parent offers eligible targets and checks their stored
  configuration again before accepting a new task. In particular, native OpenAI requires
  a separate moderation request which the lease cannot authorize. Chat memory writes also
  require an execution surface the lease does not supply. Such a target remains
  available for synchronous delegation. The worker also verifies credentials, tool approvals
  and current execution authority when preparing the run.
- **Work notifications.** The notice in the user's notification inbox that work they
  were not watching has ended is its own setting (`chat.work_notifications`). With it off
  new tasks are still accepted, results still reach the parent conversation, and approval
  requests keep their own lifecycle; only the notice is missing. Company and organization
  preferences apply when a notice is queued and again before delivery, so muting drops
  pending and new notices. `CHAT_WORK_NOTIFICATIONS_ENABLED=false` stops queuing new
  notices for the whole installation (notices queued before it are still delivered) and
  stops nothing else. Giving the parent a result never counts as a notice.
- **Execution.** The child run is accepted with the task and handed to a run worker in
  the same transaction (`conversation.run` job). The task keeps running after the parent
  has answered. During a run worker outage, its initial run, follow-ups and approved
  resumes stay queued until a worker can claim them. User-started independent jobs retain
  the normal chat execution policy.
- **Result.** When the task's current run ends, its result is recorded in the parent
  conversation's inbox as `subagent_result` (`results.py`) and reaches the agent once:
  a new run if the parent is idle, the next model call if it is working, after the
  decision if it waits for an approval. The worker delivers right after the child's
  terminal commit; the queue recovery (every 5 s) delivers what a stopped worker left.
  A task stays open (`result_owed`) while a follow-up waits for its own run, so that
  run's result is delivered too and the earlier one is marked as not its answer. A
  subagent set to `notify_parent: false` leaves only the user's notification.
- **Follow-up.** `update_async_task` records a `parent_instruction` in the task's own
  conversation. `enqueue` hands it to the working subagent at its next model call;
  `interrupt` stops that run and starts over with it. A subagent waiting for the user's
  approval keeps the follow-up until the decision, whatever the strategy. A run started
  by a follow-up belongs to the same task (`job_run_lineage`). A task that was cancelled
  or ran out of time drops the follow-ups its run never took and does not start again.
- **Turns.** Accepting a task and letting it work are separate (`slots.py`). Every
  accepted task has its run and its `conversation.run` job at once and its tool call
  returns the task id; a task's job is stored with a start time no worker reaches and is
  moved to "now" while fewer tasks of the conversation work than
  `agents.async_subagents.max_concurrent` (default 3). A turn is held by a job a worker
  may claim and is free when the run stops being active, however it ended, including a
  stop for the user's approval, so the next waiting task starts while that one waits.
  The run the user's decision starts is accepted with the decision and waits in the same
  line, ahead of tasks that have not begun; a follow-up's run waits there too. Turns are
  handed out when a run is handed to the workers, right after a task's run ends, and by
  the queue recovery, counted under the company's run capacity lock. Waiting uses none of
  the task's time. A cancelled or timed-out task is never given a turn: the recovery
  cancels a run such a task left waiting and closes the job of a run that ended while it
  waited. The recovery runs whatever `INBOX_AGENT_SOURCES_ENABLED` says, so runs accepted
  before a switch-off are still started or closed.
- **Limits.** Unfinished tasks per conversation, counting working, waiting for a turn,
  waiting for approval and finished tasks a follow-up has opened again
  (`agents.async_subagents.max_open`, default 20; past it `start_async_task` and a
  follow-up that would open a finished task are refused and nothing is queued), minutes
  a task may work
  (`agents.async_subagents.max_minutes`, reported as `timeout`), and the inbox's limit on
  runs the parent starts without its user.
- **Asking before a hand-off.** Starting, redirecting and cancelling a background task
  are decided like `task` (`tool_risk.judged`, `tool_modes.decide`): handing work to a
  connected subagent has no risk level of its own, so a level's action (`write_internal`)
  does not reach it and nothing is asked by default. The subagent's own tools ask where
  they must. What was said explicitly still applies: the company's always-ask list for
  the tool or for `task`, its tool policy for the tool, for `task` or for one child
  agent (`agent:<id>`), and the agent's own setting for any of them. The tools keep their
  `write_internal` level, and each task an agent starts is recorded as
  `conversation.independent_job_create` with `origin: "agent"`.
- **Approval in the parent conversation.** The parent's work panel shows how many tasks
  are done, working, waiting for a turn and waiting for approval, and lists the waiting
  tasks' own approval requests (`GET /api/approvals?parent_conversation_id=`). The user
  decides them there through the inbox decision (`POST /api/approvals/{id}/decision`):
  the same request row, checks and resume as the inbox and the task's conversation, so a
  request decided anywhere is decided once. The parent agent has no tool to decide. The
  panel reads the task list and the requests; it publishes no work notice.

### Requests between conversations

An agent can pass work on to another conversation its user has with it
(`backend/app/conversation_messages/`): "tell the earlier session to add the research and
update the page". It finds the conversation with `search_conversations` and sends the
request with `send_to_conversation(conversation_id, message, expect_reply)`.

- **Reach.** The same conversations the agent can look up: ordinary conversations of the
  same owner with the same agent in the same organization, other than the one it is in.
  The owner may still have to be allowed to run the agent (the inbox checks it).
- **Not the user.** The request is recorded in the target's inbox as
  `conversation_message`, labelled as coming from another conversation. Whatever it leads
  the target's agent to do needs the approvals it would need from the user.
- **One reply.** With `expect_reply`, the request carries `reply_state = "expected"`.
  When the run that handled it ends (the run it started, the run that took it at a model
  call, or the run that resumed the approval it was held for), the answer is recorded in
  the sender's inbox as `conversation_reply` and the request becomes `sent`. A reply
  never expects a reply.
- **No loops.** A run that an agent's input started (`inbox_source` on the run) cannot
  send requests, a run sends at most three, and the inbox's limit on runs nobody typed for
  applies to both sides.
- **Settings.** The organization allows it with `chat.conversation_messages`; the
  agent's editor connects the tool with `runtime_policy.reference.conversation_messages`
  (off by default). The owner must opt in to receiving requests from other conversations
  with `chat.conversation_messages.receive`. `INBOX_AGENT_SOURCES_ENABLED` stops it everywhere.
- **Audit.** `conversation.message_send` and `conversation.message_reply` record the two
  conversations, the run and where the input was placed.

### Past conversations

A root chat run can look up its user's earlier conversations with the same agent through
four read-only tools (`backend/app/conversation_reference/`): `search_conversations` and
`list_artifacts` match titles and file names, `read_conversation` and `read_artifact` read
through the resource-context resolver the user's own attachments use. The reach is the same
organization, the same owner and the same agent, ordinary conversations only. It is the
`chat.past_conversations` feature setting (company, organization, then the user's own
switch) and can be disconnected per agent in its runtime policy (`reference`). A conversation
captures that agent policy at creation. A subsequent lookup refreshes membership, agent
authorization and the company, organization and user setting. Prepared runs and child
agents do not inherit these tools.

Recent frontend refactors:

- `6770ba7` extracted agent settings draft state to
  `use-agent-settings-draft.ts` and `agent-settings-draft.ts`;
- `12c8b98` split heavy markdown/artifact previews behind lazy boundaries;
- static UI copy is expected to live in `frontend/messages/ko.json` and
  `frontend/messages/en.json`.

## Agent API

External callers use `/v1` endpoints with `moldy_sk_...` API keys:

- deployments are managed through `/api/agent-api/*`;
- runtime calls include `/v1/runs/wait`, `/v1/runs/stream`, `/v1/threads`,
  Dify-style compatibility endpoints, and OpenAI-compatible chat completions;
- API deployments require fixed agent identity;
- API keys are user-owned and scoped to deployments.

See `docs/agent-api.md` for request examples.

## Recent Source-Aligned Changes

| Date | Commit | Change reflected in docs |
|------|--------|--------------------------|
| 2026-09-05 | current source | Add RuntimePolicyV1 enforcement, first-writer-wins conversation snapshots, and run provenance through M71/M72 |
| 2026-06-14 | implemented | Add SDK top-level history hydration and harden LangGraph v3 assistant-ui/subagent message projection |
| 2026-06-13 | implemented | Add LangGraph v3 Agent Streaming Protocol BFF path, assistant-ui bridge, and deterministic v3 E2E |
| 2026-06-07 | `e2178d6` | Split executor into facade + runtime component builder + stream runner + MCP/skill modules |
| 2026-06-07 | `243b5db` | Split conversation router responsibilities into CRUD/messages/branches/files/traces |
| 2026-06-07 | `6770ba7` | Extract frontend agent settings draft hook/lib |
| 2026-06-07 | `ca54bdc` | Defer conversation creation until first message |
| 2026-06-07 | `12c8b98` | Lazy-load heavy chat preview modules |
| 2026-06-06 | `83bf67d` | Add generated file artifacts, `m59_conversation_artifacts`, and artifact preview/library |
| 2026-06-05 | `05e6ea6` | Wire subagent chat delegation and runtime identity |
| 2026-06-05 | `def260b` | Add long-term memory controls, memory tools, settings UI |
| 2026-06-05 | `d5fe960`, `08f5371` | Document E2E capture workflow and GitHub connector PR fallback |

## Open Technical Risks

- Scheduler leadership is continuously fenced and retried when concurrent
  worktrees share one PostgreSQL database. The active leader reconciles trigger
  definitions written through non-leader processes without resetting unchanged
  interval schedules; scheduled trigger execution rechecks lock ownership.
- Artifact and preview surfaces date from `m59_conversation_artifacts` and should keep getting E2E
  coverage around branch links, shares, and generated-file permissions.
- Marketplace MCP/Agent publish/install is implemented; external authentication,
  complex dependency/binding combinations and long-running operations need broader coverage.
- `docs/archive/agent-sessions/CHECKPOINT.md` and older execution notes are historical records, not current
  architecture references.
