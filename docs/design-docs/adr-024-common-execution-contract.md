# ADR-024: Common Execution Contract for New Features

- Status: Accepted (2026-11-01; gaps listed under Consequences are open)
- Date: 2026-11-01
- Decision owners: Moldy runtime, authorization and persistence boundaries
- Source: Moldy feature plan v2 (2026-10-27), section 4.3 and release unit 0A

## Context

The feature plan adds 25 features: knowledge search, DB and OpenAPI connections,
an MCP gateway, model kinds, attachments to the model, guardrails, an approval
inbox, workflows, and others. Each one touches the same questions: who the run
acts as, which company it belongs to, which versions it uses, what it costs,
what happens to its files, and what a retry does. If every feature answers these
on its own, they will drift.

Several answers already exist in code but are not written down as a contract,
and some are missing. This ADR records what is guaranteed today and the rule new
features follow. It does not change runtime behavior by itself. Each rule names
the test that proves it, so a feature PR can show it complies.

Paths are relative to `backend/app/`.

## Decision

### 1. Execution paths

**Today.** Two paths exist. The legacy path builds the agent in
`_prepare_agent`. The prepared lease path (`PREPARED_RUN_LEASE_ENABLED`, on by
default, `config.py`) compiles the root and child graphs once and freezes the
binding, snapshots, tool access and secrets in a process-local lease
(`agent_runtime/runtime_config.py`). Only a digest is persisted
(`models/conversation_run.py`, `runtime_materialized_at` + sha256). Shapes the
lease cannot carry fall back to the legacy path for a listed reason
(`agent_runtime/prepared_run_input_policy.py`, `LEGACY_FALLBACK_REASONS`).

Entry points: chat (send, edit, regenerate, resume, `run.start`, `input.respond`,
fork) and the input queue reach `_run_conversation`; the Agent API
(`agent_api/run_execution.py`) and triggers (`agent_runtime/trigger_execution_invoke.py`)
have their own launchers; subagents are built in `agent_runtime/subagents.py`
or inside the lease.

**Rule.**
- A feature PR states which paths it supports. Supporting only the legacy path
  is allowed, but the lease path must then fall back with a new
  `LEGACY_FALLBACK_REASONS` entry, never fail silently or run without the
  feature.
- A feature that changes what the model or a tool sees is tested on both paths
  or on the legacy path plus the fallback.
- Every entry point listed above is either supported or refused with an explicit
  error. A feature does not apply to chat only by accident.

### 2. Identity and company isolation

**Today.** `accept_owned_execution` (`services/agent_execution_acceptance.py`)
writes `org_id`, `tenant_id`, `run_source`, `invoker_type`, owner,
`on_behalf_of` and `credential_subject` onto the run and each participant
(`tenancy/attribution.py`). `per_user` acts as the chat caller; `fixed`,
triggers and API calls act as the owner. The credential itself is resolved at
prepare time (`agent_runtime/credential_resolution.py`): agent credential, then
model default, then the subject's own matching credential, then a company shared
key designated to the organization. There is never a fallback to a system key.

**Rule.**
- Identity is fixed at accept time from the run row, never re-derived from the
  request or from model arguments. Folder ids, connection ids, user identity and
  row filters are filled by the server (feature plan 4.1).
- The credential subject is fixed at accept time. The concrete key may still be
  resolved at prepare time, but only within that subject and company. A feature
  that adds a credential use records the scope (`personal` or `tenant`) the way
  `credential_resolution` does.
- Tests: the same user in two organizations, the same file hash in two
  companies, `fixed` and `per_user`, a company shared key, and each entry point
  (chat, API, trigger, subagent).

#### MCP 연결 식별과 도구 이름

MCP 도구를 탐색할 때는 서버 URL과 전송 헤더를 함께 비교한다. 같은 게이트웨이 주소라도
`X-Tenant`나 인증 헤더가 다르면 다른 계정의 도구를 받을 수 있다. 헤더를 정렬해
직렬화하고, 헤더 값과 URL의 인증 정보·경로 매개변수·쿼리는 서버의 마스터 키로
계산한 HMAC으로 구분한다. 이렇게 하면 연결을 구분하면서도 도구 이름에 비밀값이
드러나거나 이름만으로 짧은 토큰의 추측값을 대조하는 일을 막을 수 있다.

도구 이름이 겹치지 않으면 원래 이름을 유지한다. 그래야 기존 승인 카드와 사용량
기록에서 같은 도구를 알아볼 수 있다. 이름이 겹치면 기본 실행 경로에서는 서버 이름과
짧은 해시를 붙인다. 여러 모델 제공자가 받도록 영문자로 시작하고 영문·숫자·밑줄·
붙임표만 써서 64자 이내로 만든다. 해시에는 등록된 서버
ID와 원래 도구 이름을 사용한다. 서버 ID가 없는 예전 설정에는 연결 식별값을 쓴다.
같은 설정과 마스터 키라면 다른 워커에서 승인 대기를 재개해도 같은 이름을 얻어야 한다.
프로세스마다 달라지는 Python의 `hash()`는 이 용도에 맞지 않는다.

준비된 실행에서는 충돌한 이름에 `srv_`로 시작하는 식별자를 붙인다. 한 연결이
등록 서버 하나에만 대응하고 그 서버의 연결도 하나라면 서버 ID를 사용하므로
자격 증명을 교체해도 별칭을 복원할 수 있다. 그 밖의 경우에는 연결 식별값을
사용하므로 자격 증명이나 마스터 키를 교체하면 이름이 달라질 수 있다.
두 실행 경로 모두 도구 참조에 원래 이름을 보관하고, 저장된 승인 규칙을 이번 실행에서
모델이 호출할 이름에 적용한다.

구현과 회귀 사례는 [기본 MCP 로더](../../backend/app/agent_runtime/mcp_tool_loader.py),
[준비된 실행의 MCP 로더](../../backend/app/agent_runtime/mcp_strict_loader.py),
[연결·이름 테스트](../../backend/tests/test_mcp_tool_names.py),
[승인 규칙 테스트](../../backend/tests/test_hitl_renamed_mcp_tools.py)에 있다.

### 3. Revocation timing

**Today.** Every execution entry goes through the canonical gateway
(`authz/organization_execution_gateway.py`), which locks tenant, organization,
memberships, user, agent and conversation, and fails closed on a suspended
company, an inactive user or a removed member. Queue launch re-authorizes the
target and the frozen resource context (`services/conversation_run_queue_launch.py`).
Under a lease, a fresh permit is taken before each provider call, tool call and
child launch (`agent_runtime/lease_dispatch_permit.py`). The permit checks
company, membership and user, not resource grants. The legacy path does not use this permit. `organizations.authz_epoch` is bumped on revocation but is not
read by the runtime.

**Rule.**
- A revocation takes effect at the next boundary: queue launch, run start,
  resume after approval, and (lease path) the next provider or tool call. A call
  already in flight is not interrupted.
- A new resource type (knowledge folder, DB connection, OpenAPI server) is
  re-checked at tool-call time, not only at materialization, because the lease
  permit does not cover resource grants. Search caches and citations are
  filtered by the same check.
- An approval resume re-checks identity, permission, expiry and the original
  arguments before running (feature plan C5).
- Tests: revoke after queue accept, while waiting for approval, and just before
  execution; suspend the organization before execution.

### 4. Version pinning

**Today.** The runtime policy is pinned per conversation and copied to each run
(ADR-022; `services/conversation_runtime_policy.py`). Resume requires an exact
match. Model, tools and skills are not pinned: they are read from the live agent
row at each run start, including queued runs and resume.

**Rule.**
- Pinned per conversation (ADR-022): runtime policy.
- Pinned per accepted input: anything the user chose or attached for that input
  (selected model in B2, attachment version and input form in B3, guardrail
  policy version in C4). The value is stored with the input
  (`ConversationRunInput` or the run row) at accept time and re-validated, not
  re-chosen, at execution.
- Live at run start (unchanged): agent model, tools and skills, until a feature
  needs them pinned. A feature that pins one of them adds a column and a
  resume/fork rule in the same PR.
- Tests: change the setting after accept, then run, resume and fork; the stored
  value is used.

### 5. External side effects

**Today.** Lease provider calls retry three times with a new permit each time;
SDK retries are off (`agent_runtime/lease_provider_retry_policy.py`).
`ToolRetryMiddleware` is banned under a lease. MCP tools make a single attempt.
Risk levels decide approval and block write tools in triggers (`tools/risk.py`).
There are no idempotency keys and no unknown-outcome state for tool calls.

For chat streams, `CHAT_STREAM_RETRY_PROVIDERS` selects provider families for
bounded model sends. To retry an in-band concurrency-limit or gateway-timeout
frame, register the gateway that produced it in `CHAT_STREAM_RETRY_ORIGINS`,
a JSON object mapping each provider to verified origins. For example, a
verified custom endpoint could use
`{"openai_compatible":["https://gateway.example:8443"]}`. Both settings
default to empty. The selected SDK client's effective base and the failed
HTTP response must have the same registered scheme, host, and port, including
after a model override, fallback, or redirect. A replacement send triggered by
one of these frames requires a currently registered destination. Removing a
gateway during backoff stops that replay. In the direct path an opted-in model call
shares up to three sends with its fallback candidates. A prepared call reopens
its dispatch permit for each attempt. A delivered SDK chunk, including a
role-only chunk or a tool-call fragment, closes automatic replay for that call.
When an opted-in stream fails at this point, the run records
`partial_model_stream`. The chat can show the bounded, redacted partial text
and observed tool status on its original branch. The user can edit a fresh
continuation before sending it. Per-attempt logs record only the attempt
number, whether output started, and the outcome.

An ordinary chat enrolled in worker recovery reserves each model send before
network I/O. The run's owner lock protects the count for each LangGraph
checkpoint and task. A successor inherits the remaining sends, including
reservations made just before a crash. It stops when prior sends cannot be
verified. Each run tracks up to 256 task hashes. Beyond that, the current
worker can finish with its local limits and a later generation stops before
its next model send. Apply migration `i50_chat_model_attempts` and upgrade
all eligible workers before enabling both features. For a rollback, stop new
enrollments and finish or stop existing enrolled runs before restoring older
workers or dropping the column.

**Rule.**
- Tool calls that change external state (write, send, delete) are never retried
  automatically. Read calls may be.
- A connection feature declares an idempotency class per operation: `none`,
  `key` (accepts an idempotency key Moldy derives from run id and tool call id),
  or `read`. Destructive `none` operations require approval in unattended runs.
- When a process stops after sending and before storing the result, the outcome
  is recorded as `unknown`, distinct from success and failure, with a manual
  check path. This is new and lands with the first connection that writes
  (Spore change operations, feature plan A3).
- Tests: stop the process before sending, after sending, and before storing the
  response.

### 6. File lifecycle

**Today.** Company files live under `tenants/<tenant_id>/`; reads are checked
against the row's company (`storage/paths.py`). Limits are per file and per run
(`config.py`): upload 20 MiB, artifact 100 MiB, 100 files per run. There is no
storage quota and no trash for conversations or artifacts. S3 is not
implemented. Orphan uploads are collected by GC; retention cleanup is best
effort after the delete commits (`services/retention/conversations.py`).

**Rule.**
- New stored files use `tenant_relative()` paths. Every cleanup path that
  deletes them resolves the same function, and has a test that leaves zero files
  (PR #329 fixed one case that did not).
- Database rows commit first, file deletion follows, and a failed deletion
  leaves an orphan for GC rather than undoing the row delete.
- Quotas, trash and per-file retention are defined in B3 before they ship; until
  then no feature adds its own quota rule.

### 7. Usage accounting

**Today.** `token_usages` has one row per run, unique on `run_id`
(`services/chat/usage.py`). Subagent tokens are summed into the parent run's
metrics by namespace (`agent_runtime/run_metrics.py`). A HITL resume is a new run
with `parent_run_id`, and a pre-input baseline prevents double counting
(`agent_runtime/run_metrics_baseline.py`). `daily_spend_*` is written through an
in-memory batch queue that can drop rows on failure (`services/spend_writer.py`).
The requester's scope pays (`hooks/builtin/spend_hook.py`).

**Rule.**
- Counting units: logical request (one user input), run (one execution
  attempt), model call, and child call. Each total is derived from one of these
  without double counting. `parent_run_id` is not used to decide whether a run
  is a child (feature plan F1); a resume is a run, not a child call.
- Non-token units (embedding batches, rerank documents, audio seconds, images)
  are recorded as unit usage events, not converted to tokens.
- Background work (indexing, test calls) names its payer when it is designed:
  the folder or connection owner's scope, never the platform.
- Tests: a request with an approval resume and a subagent call has no duplicate
  in any total.

### 8. Migration and rollback

**Today.** Schema changes use expand, backfill, then contract (m81 to m83), with
real downgrades. Behavior changes ship behind flags with a legacy fallback.

**Rule.**
- Same pattern for new tables and columns. A migration that cannot be reversed
  says so in its docstring and in the PR.
- Turning a flag off must leave existing rows readable and runs recoverable.
  Set `PREPARED_RUN_LEASE_ENABLED=false` for the API and both workers to
  route new ordinary runs through the legacy path. Independent jobs still
  require leases. Eligible checkpoint-recoverable chat retains its generation
  fence in either mode. Live chat tools and per-call connection checks also
  retain their existing executor when a lease cannot carry them.
- The durable marker pair selects prepared recovery in either mode
  (`services/conversation_run_prepared_recovery.py`). A fresh remote heartbeat,
  local task or live lease protects its owner. A lost lease ends the run and
  its claimed input without replay. Pending UI inputs pause after failure.
  Cancellation preserves the existing acknowledgment and Room stop rules.
  Record incomplete usage when counters are missing. Never reconstruct a lease
  from a checkpoint or rerun a tool to infer its result.
- Tests: stop a backfill midway and rerun it; roll back and replay existing
  conversations.

### 9. External API compatibility

**Today.** The Agent API has only `/v1` with Dify- and OpenAI-style shims
(`routers/agent_runtime_api.py`). `AgentRunRequest` accepts unknown fields
(`schemas/agent_api.py`); the OpenAI shim ignores everything except model,
messages and stream. There is no request idempotency outside chat queue inputs
(`client_request_id`). Deployment `daily_token_limit` and
`rate_limit_per_minute` are stored but not enforced.

**Rule.**
- A new external contract (OpenAI Agents API in E2, messenger webhooks in E4)
  pins the spec and SDK version it targets, publishes the supported subset, and
  rejects unsupported options with an explicit error instead of ignoring them.
- Requests that create work accept an idempotency key; a repeat with the same
  key returns the original result.
- Existing `/v1` behavior is kept as is. Tightening it (rejecting unknown
  fields, enforcing the stored limits) is a separate, announced change.

## Consequences

- Each feature PR includes a short "execution contract" section listing the nine
  items: supported paths, identity rule, revocation boundary, pinned values,
  side-effect class, file paths, usage units, migration, and external contract.
  "Not applicable" is a valid answer with a reason.
- Gaps recorded above are owned by the feature that first needs them: resource
  re-check at tool time (A1, A2, A3), `unknown` outcome (A3), unit usage events
  (B1), quotas and trash (B3), and idempotency keys on the API (E2).
- Test names "all E2E pass" are not evidence by themselves. Results record
  which of scripted, live provider, native PostgreSQL with RLS, external OAuth
  and browser runs were executed.

## Related

- ADR-002 checkpointer, ADR-011 stream resume, ADR-012 HITL middleware,
  ADR-013 service LLM keys, ADR-016 multi-user auth, ADR-018 relative storage
  paths, ADR-020 run event adapter, ADR-021 trace redaction, ADR-022 runtime
  policy lifecycle, ADR-023 organization authorization.

## 접수와 권한의 유효 기간

### 룸에서 접수한 명령과 공개할 결과

룸은 명령을 접수할 때 참여할 에이전트 쌍을 확인하고 실행 기록에 고정한다. 이후 에이전트를 삭제해도 당시 참여자와 종료 결과를 바꿀 수 없다. 명령 하나에는 최종 결과를 한 번만 기록한다. 제한된 미리보기를 공개할 권한은 원래 요청자에게 있다. 룸을 관리할 권한만으로 다른 사람의 요청을 공개할 수는 없다.

텍스트 전용 룸은 접수한 보호 정책을 적용하는 네이티브 프로토콜 경로에서만 텍스트를 공개한다. SDK가 파일 쓰기를 지시하거나 다른 제공자에게 내용을 보낼 여지를 줄이기 위해 이 경로에는 검토한 미들웨어와 텍스트용 지침만 제공하고 도구 스키마를 제외한다. 실제 디스패치에서도 실행 소유권을 확인한다. 자동 목표 실행에서도 호출을 가로채 조기에 반환할 수 있는 미들웨어보다 목표 제한을 먼저 적용한다. [룸 실행 기록](../../backend/alembic/versions/i72_room_work.py), [명령과 결과](../../backend/alembic/versions/i73_room_journal.py), [텍스트 전용 실행](../../backend/app/agent_runtime/room_text_surface.py).

### 외부 API의 요청 기록과 워커 인계

Agent API는 키에 연결된 배포 ID 전체로 접근 범위를 확인하되, 실행 설정은 요청받은 배포에서만 읽는다. 실행 잠금을 잡기 전에 키 소유자의 현재 배포 권한을 확인한다. 접수가 거부돼도 호출자가 조회할 API 요청 기록에는 이유를 남긴다. 실제 실행과 워커 작업은 접수에 성공해야 생긴다.

작업을 맡을 수 있는 종류의 워커로 보낸다. 보호 정책이 꺼짐으로 접수된 룸도 그 사실을 이해하는 워커가 맡아야 한다. 큐 입력이 정리되거나 재등록돼도 기존 작업의 연결을 보존한다. 허용된 사용자 실행은 API에서 처리할 수 있지만 독립 작업은 워커 복구를 기다린다. 동기 API 대기 시간이 끝나면 현재 실행을 돌려줘 같은 실행을 조회할 수 있게 한다.

워커 작업의 소유권을 다시 얻었다고 실행을 처음부터 보내지는 않는다. 다시 맡을 수 있는 작업은 오래된 실행 정리 대상에서 제외하고, 시작한 흔적이나 확정된 결과가 있으면 그 상태부터 대조한다. 이전 호출의 부수 효과를 중복시킬 수 있기 때문이다. [배포 권한 조회](../../backend/app/agent_api/dependencies.py), [API 실행 접수](../../backend/app/agent_api/run_acceptance.py), [API 작업 회수](../../backend/app/agent_api/run_jobs.py), [실행 워커 배정](../../backend/app/conversation_runs/jobs.py).

### 준비된 실행의 권한과 자식 호출

준비된 실행은 잠근 에이전트 트리와 승인된 접근 계획으로 루트와 자식을 구성한다. 각 자식에 허용한 모델·도구를 명시해 SDK의 기본 상속으로 루트 전용 도구가 넘어가지 않게 한다. 리스에는 참여자별 권한을 대조할 목록을 고정한다. 디스패처는 일반 도구 래퍼보다 먼저 검증된 위임 호출을 받아야 하며, 제어 입력도 확인된 자식에게만 보낸다. 독립 작업은 모델·도구 호출뿐 아니라 재시도와 요약에서도 이 권한을 다시 확인해야 하므로 리스가 필요하다.

잠금을 보유하는 동안에는 선택한 MCP의 탐색 시간을 제한하고 임시 연결을 닫은 뒤 준비 완료를 기록한다. 탐색용 그래프와 최종 그래프에 같은 도구 위험 정책을 적용하되 기록을 남기는 가드레일은 최종 그래프에만 설치한다. 일반 실행의 DB 쓰기 훅은 리스가 허용한 쓰기 범위를 벗어나므로 건너뛴다. 아카이브 쓰기도 해당 실행의 권한으로 제한한다. 새 쓰기를 꺼도 기존 기록을 읽을 권한은 따로 판단한다.

이미 접수한 자식은 이후 설정이 바뀌어도 당시의 컴파일러와 제약을 따른다. 개별 위임 대상의 실패로 다른 자식까지 중단하지 않는다. 연결을 저장하는 자식은 부모 실행 잠금 안에서 등록하고, 필요한 기존 연결이 사라졌다면 재생성하지 않는다. 연결이 없던 구버전 호출은 기존 처리 경로를 사용한다. [접근 계획과 자식 트리](../../backend/app/agent_runtime/subagents.py), [준비 그래프 구성](../../backend/app/agent_runtime/prepared_run_materializer.py), [리스의 실행 훅](../../backend/app/agent_runtime/agent_invoke_runner.py), [위임 연결 보관](../../backend/app/child_tasks/persistence.py).

### 자동 목표와 작업공간의 쓰기 경계

자동 목표에서는 생성자나 도구 탐색만으로 프로세스가 시작될 수 있으므로 검토한 작업과 미들웨어를 구성 전에 고른다. 파일 권한은 SDK와 같은 숨김 파일 패턴 규칙을 사용한다. 빈 루트에서는 허용 규칙을 만들지 않는다. 빌더 쓰기는 해당 초안에, 실행의 쓰기는 확인된 출력 루트 안에 제한하며 다른 세션과 미리보기는 보호한다. 실제로 파일을 열 때에도 경계를 확인한다. 스냅숏은 검사한 파일과 열린 파일의 신원이 같아야 하며, 여러 경로와 연결된 파일은 경로만으로 소유권을 증명할 수 없어 제외한다.

샌드박스 ID가 사라졌을 때는 소유권 기록과 일치하는 대상이 하나일 때만 복구한다. 원격 조작과 정리는 소유권을 확인한 제공자 연결에서 수행한다. 목표 산출물 복구는 종전 쓰기 권한을 종료하고 소유자의 준비된 스냅숏을 읽는다. 스킬이나 스냅숏 명령을 다시 실행하면 복구해야 할 결과 자체가 달라질 수 있다. [파일 권한 규칙](../../backend/app/agent_runtime/filesystem_permissions.py), [스냅숏 파일 확인](../../backend/app/agent_runtime/runtime_snapshot_catalog.py), [샌드박스 소유권과 회수](../../backend/app/agent_runtime/goal_sandbox_cleanup_provider.py), [자동 목표의 도구 선택](../../backend/app/agent_runtime/runtime/goal_run.py).

### 첨부와 추가 지시를 모델에 전달하는 시점

체크포인트에는 첨부 참조를 저장하고 모델 호출 직전에 최근 것만 펼친다. 이미지는 지원 크기로 줄이고 오래된 이미지는 안내 문구로 바꿔 제공자의 입력 한도를 지킨다. 포크 편집에서는 확인된 체크포인트 앞부분을 보존하고 새로 붙은 사용자 입력만 해당 대화의 첨부와 대조한다.

추가 지시는 항목별로 접수·거부 결과를 기록한다. 한 항목의 거부가 같은 묶음의 다른 항목을 취소하지 않기 때문이다. 복구할 때는 실제로 준비한 입력 전체가 저장한 전달 단계와 일치해야 한다. 일부 첨부나 별도의 문맥 메시지만으로는 전달을 확정할 수 없다. 룸에서 이미 모델로 보냈다고 기록했지만 결과가 남지 않은 보충 입력은 자동으로 다시 보내지 않는다. [모델 첨부 입력](../../backend/app/agent_runtime/attachment_inputs.py), [추가 지시 처리](../../backend/app/agent_runtime/chat_steer_middleware.py), [전달 단계 복구](../../backend/app/chat_recovery/steer_delivery.py), [룸 보충 입력 기록](../../backend/app/conversation_gate/room_model_supplements.py).

### 모델 전송과 사용량을 확정하는 시점

모델 사용량은 출력 검사 전에 수집한다. 출력 공개가 차단되거나 최종 그래프 상태 전에 실패해도 이미 발생한 호출은 사라지지 않는다. 외부에는 검사한 실패 설명만 돌려준다. 토큰 전체에 대응하는 가격이 있고 저장 정밀도 범위에 들 때만 합계 비용을 확정한다. 회사 범위의 훅은 요청자의 원래 조직에 성공한 호출의 보고 사용량을 반영한다. 일반 준비 경로에서 선택적인 한도 조회가 실패하면 기록을 남기고 준비를 계속한다.

룸에서는 실제 전송 직전에 권한과 등록 모델을 확인한다. 도구가 붙은 모델 복사본도 같은 행위자 결정을 따르며, 호출별 콜백과 비동기 전송을 분리하고 외부 응답을 기다리는 동안 DB 트랜잭션을 잡지 않는다. 보조 모델이 카탈로그에서 사라졌다면 가격을 알 수 없는 다른 모델로 보내지 않는다. 사용량을 받지 못해도 비용이 발생할 수 있으므로 보내기 전에 미측정 기록을 남긴다. 문맥 편집용 토큰 추정은 로컬에서 수행한다. 검토 모델도 공유 클라이언트 설정을 바꾸지 않고 호출별 SDK 자동 재시도를 끈다.

예약한 룸 후속 호출의 차감은 준비 단계가 아니라 허가된 제공자 전송 시점에 이뤄진다. 재시도 때도 새로운 전송 허가를 얻은 뒤 횟수를 센다. 대기 중 취소하면 새 호출 비용을 잡지 않는다. 자식 호출은 루트 사용 주체에 합산한다. 자식만 중단될 수 있으므로 완료 처리는 물리 실행 소유권을 확인한 루트 한도 검사만 맡는다. 신규 실행을 막은 뒤에도 이미 접수된 룸 작업에는 처리 시점의 비용 정책을 적용한다. [출력 검사와 사용량](../../backend/app/agent_runtime/langgraph_streaming.py), [재시도 전송 허가](../../backend/app/agent_runtime/lease_bound_model.py), [룸 제공자 호출](../../backend/app/agent_runtime/room_call_guard.py), [룸 한도 중단](../../backend/app/agent_runtime/runtime/room_quota_stop.py), [선택적 한도 조회](../../backend/app/agent_runtime/runtime/usage_guard.py).

### 워커 인계 후 재실행할 수 있는 범위

재개하려면 원래 구성을 재현하고 현재 권한을 다시 확인할 수 있어야 한다. 재현할 수 없는 의존성이 있어도 첫 실행은 가능하되 자동 복구 대상에서는 제외한다. 메모리와 체크포인트 커서는 각각 확인된 경로에서 복원한다. 구버전과 실질적으로 같은 입력은 기존 다이제스트를 유지한다. 예전 룸 리스에 없던 선택 필드는 직렬화에서 빼되, 원래 첨부·전달 방식과 루트 모델 전송 한도는 유지한다. 날짜를 해석하는 기준도 최초 실행 시각을 사용해 자정을 넘긴 재시작이 지시의 의미를 바꾸지 않게 한다.

부수 효과 여부는 턴 기록, 호출 주체, 도구, 인자를 함께 대조한다. 검토한 자격 증명 없는 읽기 도구의 성공 결과만 크기를 제한해 도구가 반환하는 즉시 저장한다. 그래야 바깥 미들웨어가 결과를 받기 전 워커가 멈춰도 재사용할 수 있다. 쓰기의 확인 응답이 불확실하면 체크포인트에 결과가 있어도 자동으로 반복하지 않고 사람의 판단을 기다린다. 취소는 그래프 노드 경계에서 유지해 다음 제공자 재시도로 바뀌지 않게 한다. 동료 요청과 룸 질문은 각자의 대기·응답 기록에서 재개한다. 위임 호출에 자식 복구 근거가 빠졌다면 일반 도구 기록만으로 다시 실행할 수 없다. [복구 구성 식별](../../backend/app/chat_recovery/identity.py), [읽기 결과 보관](../../backend/app/agent_runtime/recovery_read_tool.py), [대기 중 도구의 복구](../../backend/app/agent_runtime/recovery_tool_middleware.py), [실행 날짜 기준](../../backend/app/agent_runtime/runtime/prompts.py).

### 예약과 수동 실행이 동시에 시작될 때

예약 발화와 수동 실행은 서로 다른 프로세스에서 동시에 도착할 수 있다. 먼저 실행 권한과 잠금 순서를 확정하고 트리거를 잠근 채 중복 여부를 판단한다. 재시도는 원래 예약 시각과 접수한 작업 ID를 유지한다. 종전 발화가 제공자를 이미 호출했을 수 있으면 새 발화를 만들거나 이후 예약을 변경하지 않는다.

준비된 실행은 구성 잠금 안에서 자식 권한을 해석한다. 허용된 구버전 대체 경로는 작업을 선점한 뒤 해석할 수 있으며 기존 신원 정책의 거부 결과를 보존한다. 접수 전에 사용 한도를 초과하면 실행을 시작하지 않았으므로 이번 발화만 건너뛰고 예약은 유지한다. [발화 선점](../../backend/app/agent_runtime/trigger_execution_claim.py), [트리거 실행 준비](../../backend/app/agent_runtime/trigger_execution_invoke.py), [재시도 작업 식별](../../backend/app/conversation_runs/triggers.py).

### 독립 작업의 실행 슬롯과 결과 인계

독립 대화의 열람에는 직접 접근 권한과 해당하는 부모 위임을 모두 요구한다. 취소 권한도 작업 자체에서 확인한다. 외부 권한 확인 뒤에는 로컬 연결과 정책 버전을 다시 읽고, 재개 때는 위임이 삭제된 경우와 기록 처리가 진행 중인 경우를 구분한다. 워커가 오래 대기할 수 있으므로 다음 전송 직전에는 사용 예약을 다시 확인한다.

진행 중인 실행 수와 아직 닫히지 않은 작업 수를 따로 제한한다. 큐·승인 대기는 실행 시간에 포함하지 않고 실행 슬롯을 돌려주되, 승인 대기는 열린 작업으로 계속 센다. 재개 작업에 우선권을 주고, 완료된 작업을 후속 입력으로 다시 열 때는 열린 작업 한도를 적용한다. 현재 실행의 중단은 첫 접수에서만 요청하고 이후에는 이미 접수한 입력을 재사용한다. 부모의 자동 후속 작업 한도에는 백그라운드 작업 결과와 다른 대화에서 온 응답을 함께 센다.

결과 확정 시 큐 입력과 연결 실행을 한 시점에서 읽는다. 대상 대화의 실행 권한을 확보한 뒤 작업을 잠그고 준비 상태를 재확인한다. 부모가 권한을 잃으면 부모 대화 전송을 생략하되 사용자의 독립 알림은 유지한다. 새 에이전트 입력을 막거나 부모가 사라져도 이미 접수한 실행은 워커가 정리할 수 있다. [독립 대화 접근](../../backend/tests/test_independent_child_read_scope.py), [독립 실행 권한](../../backend/app/authz/independent_job_authority.py), [결과 확정](../../backend/app/async_tasks/results.py), [슬롯과 후속 입력 테스트](../../backend/tests/test_async_task_turns.py).

### 실행 트랜잭션에서 재사용할 수 있는 권한 확인

외부 권한 확인에는 별도 시간 한도를 둔다. 잠금 단계로 들어가기 전에 받은 결정을 확정하고, 답을 받지 못한 연산은 허가하지 않는다. 권한 서비스 장애와 명시적인 거부는 구분한다. 저장점 롤백 뒤에 접수 기록을 읽을 수 있어도 종전 외부 결정은 원래 게이트웨이 트랜잭션이 온전할 때만 재사용한다.

트랜잭션의 권한 근거에는 ORM 잠금과 자문 잠금의 순서가 포함된다. 순서가 어긋나면 그 트랜잭션이 끝날 때까지 같은 근거를 재사용할 수 없다. 해당 트랜잭션에서 방금 만든 대화는 이미 확보한 정확한 범위에 포함할 수 있어 앞 단계 잠금을 거꾸로 획득할 필요가 없다. [외부 결정 확정](../../backend/app/authz/run_decisions.py), [저장점과 권한 범위](../../backend/app/authz/room_execution_scope.py), [실행 잠금 순서](../../backend/app/authz/execution_transaction_tracker.py).

### 이전 버전 워커와 저장 형식의 전환

순차 배포 중에는 모든 읽기 경로가 새 형식을 이해한 뒤 에이전트 발신 입력과 첨부가 달린 추가 지시를 허용한다. 작업공간 설정은 전환 기간에 구버전 필드에도 반영한다. 독립 대화나 발신 주체 기록이 남아 있으면 상위 위임 기록이 없어도 이전 스키마로 내리지 않는다. 구버전 워커가 남은 데이터의 권한을 판별할 수 없기 때문이다. 룸 상태 아웃박스를 내릴 때는 생산자를 잠근 채 미처리 행을 확인해 검사와 테이블 제거 사이의 새 상태 전이를 보호한다.

기능 스위치마다 중단 범위가 다르다. 전환 중 기존 목표 등록은 보존하고, 일반 실행 복구의 소유권 검사는 등록된 실행에만 건다. 새 작업·알림의 접수를 중단하는 설정과 보관된 룸 기록의 열람을 중단하는 설정은 각각 해당 경로에서 판단한다. [독립 대화 다운그레이드](../../backend/alembic/versions/i49_independent_chat_jobs.py), [룸 아웃박스 다운그레이드](../../backend/alembic/versions/i77_room_status_outbox.py), [순차 배포 설정](../../backend/app/config.py), [작업공간 설정 호환](../../backend/app/feature_settings.py).

### 대화 간 요청의 발신자와 응답 횟수

권한 확인을 기다리기 전에 입력 내용을 고정하고 수신 에이전트의 접수 잠금 안에서 대상을 확인한다. 화면에는 메시지와 함께 발신 주체를 표시한다. 에이전트가 보낸 답이 사람의 새 요청으로 해석돼 자동 요청이 이어지지 않도록 발신 실행도 확인한다.

승인 재개와 큐 이월을 거쳐도 최초 전달 기록 하나에 답변 하나만 연결한다. 공유 에이전트 생명주기 잠금을 사용하고 두 대화와 수신 권한을 확인한 뒤 답변을 읽는다. 완료된 응답만 후보로 페이지를 나눠 대기 중 요청이 결과를 가리지 않게 한다. 이력 한도는 독립적으로 시작한 입력만 세며 설치·조직 한도 중 작은 값을 쓴다. 취소된 부모 입력에도 접수 기록을 남긴다. 실제 전달을 시도한 경우에만 결과 불확실로 처리한다. 알림 선호를 꺼도 작업 전달과 승인함은 각자의 계약을 따른다. [대화 간 요청](../../backend/app/conversation_messages/service.py), [자동 입력 제한](../../backend/app/conversation_runs/automatic.py), [수신함 기록](../../backend/app/conversation_runs/inbox.py), [작업 알림 적용 범위](../../backend/app/feature_settings.py).

### 대화 삭제 후에도 남는 자격 증명 사용 기록

자격 증명 호출은 성공 또는 실패가 정해질 때 한 번 기록하고, 두 사용 원장에 같은 물리 연산의 식별자를 남긴다. 대화를 정리한 뒤에도 사용 주체와 호출 결과를 연결할 수 있다. 호출자가 같은 이름으로 보낸 부가 정보로는 원장의 제어 필드를 덮어쓸 수 없다. [자격 증명 사용 원장](../../backend/app/credentials/service.py), [호출 감사 훅](../../backend/app/hooks/builtin/audit_hook.py).

## 작업 실행과 결과 전달

### MCP 탐색 결과와 호출 시점의 인증

게이트웨이를 켜면 별도 MCP 런타임이 호출 경로에 들어가므로 설치 진단의 필수 구성 요소로 확인한다. 상태 목록에는 정기 점검 결과를 사용한다. 인증을 요구한 서버도 응답에는 성공했으므로 연결 불가와 구별할 수 있다.

도구 정의는 레지스트리 키로 가리킨다. 정의 목록이 달라져도 스키마를 바꿀 필요가 없다. 원격 도구가 한 차례 탐색에서 빠지면 마지막 관측 시점을 남겨 기존 에이전트 연결을 보존한다. 위험도 판정에 쓰는 주석은 MCP의 원래 필드명을 유지하고, 앱 메타데이터는 표준 UI 필드로 좁힌다. 외부 주소와 인증 헤더는 요청별 릴레이 토큰에 암호화해 해당 토큰에 묶는다. 앱 정의를 읽는 것만으로 호출 자격을 얻지 않게 하기 위해서다. [설치 진단](../../backend/app/install/status.py) · [도구 정의와 탐색 기록](../../backend/app/models/mcp_tool.py) · [SDK 변환](../../backend/app/mcp/sdk.py) · [릴레이 토큰](../../backend/app/mcp_runtime/tokens.py) · [상태 이력](../../backend/app/models/health_check_history.py)

### 작업 접수의 커밋과 워커 깨우기

워커에 넘길 물리 실행과 발행 작업, 필요한 봉인 명령은 한 트랜잭션으로 접수하고 커밋한 뒤 워커를 깨운다. 승인 재개에서도 저장된 답과 실행에 대응하는 발행을 함께 확정하며, 세이브포인트를 여는 발행이 마지막 쓰기다. 프로세스가 깨우기 전에 멈춰도 다른 워커가 접수된 일을 찾을 수 있다.

첫 선점에서 복구용 참조를 기록한다. 처리 중에는 단조 시계로 임대 기한을 확인하고, 결과를 쓸 때는 잠금을 얻은 시점의 DB 시각과 시도 번호를 확인한다. 같은 워커가 다시 선점한 뒤 예전 시도의 결과가 도착할 수 있기 때문이다. PostgreSQL 알림은 변경과 함께 커밋하고 전용 수신 연결의 왕복을 확인한다. 예약 시각이나 임대 만료에는 새 알림이 없을 수 있어 폴링도 유지한다. 일반 작업 워커는 채팅 실행을 명시적으로 선택해야만 받도록 해 메모리·워크플로의 처리 슬롯을 보존한다. [선점과 결과 기록](../../backend/app/jobs/service.py) · [작업 알림](../../backend/app/jobs/wake.py) · [워커 선택](../../backend/app/jobs/worker.py) · [커밋 후 깨우기 검증](../../backend/tests/test_ag_ui_start.py) · [승인 재개](../../backend/app/services/conversation_resume_execution.py)

### 이미지 설명의 동의와 별도 청구

입력을 접수할 때 허용된 이미지 전송 목적지와 참조 버전을 고정한다. 이전 업로드에 동의 기록이 없으면 외부 전송을 허용하지 않는다. 파일을 조사한 다음에도 현재 바인딩과 권한을 다시 확인한다. 설명 기능을 사용하지 않거나 보조 서비스가 실패해도 일반 텍스트 대화는 계속할 수 있다. 등록된 대화에는 정해진 실패 사유만 남긴다. 공급자 응답은 실제 바이트 수와 전체 경과 시간으로 제한해 응답 헤더나 개별 읽기 제한만으로 끝없이 기다리지 않게 한다.

이미지 토큰 수는 파일 크기로 상한을 정할 수 없어 모델 문맥 길이와 출력 한도로 비용을 예약한다. 전송 시점의 청구 식별자와 요율을 고정해 주 모델과 별도로 정산한다. 중간에 권한이 바뀌거나 원본 파일·모델이 삭제돼도 이미 보낸 호출의 비용과 당시 모델을 확인할 수 있고, 재시도로 같은 공급자 호출을 반복하지 않게 한다. [접수 시 고정값](../../backend/app/models/conversation_run_steer.py) · [파일 재확인](../../backend/app/services/chat/image_description_files.py) · [전송 한도 검증](../../backend/tests/test_image_description_wire.py) · [비용 예약](../../backend/app/services/chat/image_description_provider.py) · [설명 영수증 검증](../../backend/tests/test_chat_image_description_receipts.py) · [청구 보존](../../backend/app/models/image_description_charge.py)

### 보조 모델 호출의 귀속과 미측정 비용

한 실행의 보조 모델 호출은 호출별 사용량 행을 별도로 남기고 실행 당시의 귀속을 복사한다. 룸 라우터는 호출 당시 모델을 기준으로 정산하고 사용량을 받지 못한 보조 호출도 계수한다. 스킬 평가는 가격이 확인된 사용량만 비용으로 합산하고 미측정·가격 미등록 건수를 구별한다. 조직별 일계는 고정소수점으로 더해 작은 금액이 반복해서 사라지지 않게 한다. [보조 호출 사용량](../../backend/app/models/token_usage.py) · [룸 라우터 비용](../../backend/app/models/room_router_call.py) · [평가 집계](../../backend/app/schemas/skill_evaluation.py) · [일별 사용액](../../backend/app/models/daily_spend_user.py)

### 룸의 참여자와 결정 기록

룸 작업에는 접수 당시 초대와 멤버십을 보존하고 실행 시 현재 멤버십을 재확인한다. 같은 에이전트를 다시 초대해도 이전 초대의 작업은 인계되지 않는다. 피어 요청을 재생할 때는 물리 실행 소유권을 확인하고 늦은 결과는 원래 수락한 자식 시도의 마지막 실행에 연결한다. 보관 기한이 지난 실행을 지워도 위임 당시 워커와 누적 요청·사용량은 남긴다.

보충 입력의 출처는 기록 당시 회사 범위에서 실행 연결을 확인해 고정한다. 룸 결정의 출처와 상태 이벤트도 결정 트랜잭션에 함께 쓴다. 이벤트 대기열의 범위는 원본 트리거에서 정하고 삭제 시 직접 정리한다. 실행 잠금을 보유한 워커가 룸 외래 키 잠금을 기다리며 경합하는 일을 피하면서 결정과 전파 기록을 함께 보존할 수 있다. [룸 멤버십](../../backend/app/models/room.py) · [피어 재생](../../backend/app/services/room_peer_delegations.py) · [위임 기록](../../backend/app/models/room_peer_delegation.py) · [보충 입력 출처](../../backend/app/migrations/room_supplement_integrity.py) · [결정 이벤트](../../backend/app/migrations/room_wait_event_source.py) · [상태 대기열](../../backend/app/models/room_assignment_status.py)

### 부모와 하위 작업의 권한·귀속

접수 경로와 실행 주체 유형을 함께 보고 실행 권한을 정하며, 독립 작업의 참여자와 자식 연결을 당시 상태로 보존한다. 에이전트를 나중에 삭제하거나 새로 연결해도 기존 작업의 소유권이 바뀌지 않는다. 컴파일러가 예약한 범용 역할에만 루트의 계정·도구·승인 정책을 물려준다. 저장된 하위 에이전트는 UUID에서 파생한 역할로 구분한다. 부모와 함께 준비되는 자식의 필수 미들웨어가 실패하면 자식 연결 자체가 선택 사항이어도 부모를 시작할 수 없다.

대화 사이의 지시와 응답은 송신자 범위에서 중복을 막고 회신 요청은 실행 종료까지 추적한다. 독립 작업의 진행 화면에는 도구 이름만 보인다. 인자와 결과를 보려면 자식 대화에 대한 열람 권한이 있어야 한다. [접수 주체와 연결](../../backend/app/services/agent_execution_acceptance.py) · [참여자 기록](../../backend/app/models/independent_chat_job.py) · [범용 역할](../../backend/app/services/ag_ui_general_purpose_authority.py) · [준비 점검](../../backend/app/services/readiness_service.py) · [대화 간 입력](../../backend/app/models/conversation_run_input.py) · [진행 응답](../../backend/app/schemas/independent_chat_job.py)

### 실행 중 보충 지시의 인계

보충 지시는 선점을 커밋한 뒤 그래프에 전달한다. 중단 뒤 인수한 워커는 체크포인트에 이미 반영됐는지 확인한다. 기능을 꺼도 이전에 준비한 지시는 보존하고, 승인 대기 중 들어온 지시는 재개한 실행에서 소비한다.

실행 종료와 수락이 겹치면 승인 요청·에이전트·입력의 식별자를 대조한다. 전달 여부가 불명확한 사용자 지시는 검토 대상으로 두고, 소비하지 않은 에이전트 지시는 다음 실행으로 보낸다. 사용자 목표의 변경은 해당 지시를 실제로 소비한 실행에만 귀속한다. 다른 재개 자식의 성공이나 아직 편집 가능한 큐 행만으로 적용을 확정할 수 없다. [보충 지시 선점](../../backend/app/models/conversation_run_steer.py) · [승인 대기 입력](../../backend/app/schemas/conversation_run_steer.py) · [기존 지시 보존](../../backend/app/services/chat/attachment_inputs.py) · [종료 후 정산](../../backend/app/services/conversation_run_steer_rollover.py) · [소비한 실행 확인](../../backend/app/services/conversation_run_steers.py)

### 원격 작업을 기다리는 요청의 수명

모델 호출, 외부 탐지, 파일 전송 또는 트리거 실행을 기다리기 전에 요청의 DB 연결을 반환한다. 외부 판정 뒤 쓸 내용은 실행 잠금 아래에서 권한을 다시 확인한다. 대기 중 바뀐 정책을 옛 조회로 승인하거나, 연결 풀을 모두 점유해 완료 기록까지 지연시키지 않기 위해서다. 상태 없는 외부 호출은 공유 HTTP 클라이언트에서 해당 요청의 쿠키 송수신만 제외한다. 동시 요청의 쿠키 저장소는 건드리지 않는다.

스트림은 생성기에 처음 들어가기 전이나 전송 사이에도 끊길 수 있다. 연결 종료 시 생성기를 닫고 내구성 있는 실행의 정리를 취소로부터 보호한다. [API 실행](../../backend/app/routers/agent_runtime_api.py) · [트리거 실행](../../backend/app/routers/triggers.py) · [외부 판정 후 재확인](../../backend/app/services/ag_ui_web_gate.py) · [HTTP 전송](../../backend/app/outbound/transport.py) · [스트림 종료](../../backend/app/routers/agent_runtime_api.py)

### 파일·샌드박스·보조 대화의 보관

임시 업로드와 초안의 보관 기한에는 양수만 허용한다. 0을 현재 시각으로 해석하면 사용 중인 파일까지 즉시 정리될 수 있다. 에이전트 이미지를 일시적으로 읽을 수 없으면 기본 아이콘을 표시하고 저장된 참조는 유지한다. 인라인 미리보기는 정규화한 허용 미디어 유형에만 제공하고 나머지는 다운로드로 제공하며 브라우저의 유형 추측을 끈다.

재사용할 수 없는 샌드박스가 새 작업 공간 할당을 막지 않도록 한다. 공급자 자원 정리에 필요한 식별자는 사용자나 목표의 수명과 분리한다. 보조 대화도 독립적으로 보관할 수 있어 부모를 삭제할 때 연결을 해제하고 기록을 보존한다. [정리 기한](../../backend/app/services/chat/attachments.py) · [에이전트 이미지](../../backend/app/routers/agents.py) · [업로드 응답](../../backend/app/routers/uploads.py) · [샌드박스 수명](../../backend/app/models/goal_sandbox.py) · [대화 삭제](../../backend/app/services/chat/conversations.py)

### 비용과 처리 슬롯을 확인하는 시점

대기열 접수와 초안 승격 때 지출 한도를 먼저 검사해 사용자에게 즉시 결과를 돌려주고, 실제 실행을 배정할 때 비용과 슬롯을 다시 검사한다. 회사 할당량은 새 실행에 적용하되 이미 접수한 실행의 승인 재개는 허용한다. 연구 검색은 대체 모델을 포함한 매 요청에서 실제 기록된 지출을 확인한다. 스킬 평가의 슬롯은 비용 산정 조회부터 실패 정리 범위에 넣어 조회 장애로 다음 평가가 막히지 않게 한다. [대기열 수락](../../backend/app/services/ag_ui_start.py) · [실행 할당량](../../backend/app/services/conversation_run_creation.py) · [연구 검색 비용](../../backend/app/services/research_search_policy.py) · [평가 슬롯](../../backend/app/routers/skill_evaluations.py)

### 대기열 입력에서 편집·재시도를 허용하는 범위

에이전트 수정 요청에서 필수 연결 목록을 생략하면 기존 값을 유지하고 목록을 보내면 그 전체가 새 기준이 된다. 다른 속성만 편집한 요청이 실행 전제까지 바꾸지 않게 한다.

대기열에서는 봉인한 편집·재생성·승인 명령을 사용자 입력 목록에서 제외한다. 에이전트가 보낸 입력은 발신자를 보존하므로 삭제만 허용한다. 사용자 지시는 수락한 분기를 따르고 에이전트 입력은 다음 실행 때 선택한 분기를 따른다. 재전송의 동일성은 사용자가 다시 제시할 수 있는 공개 참조로 판정해 비공개 발췌문을 다시 요구하지 않는다. 실패한 입력의 재시도는 가장 최근의 적격 실패에 대한 새 접수이며, 원문과 해당 범위의 서버 첨부 및 출력 보호만 이어받는다. 기존 체크포인트가 필요한 결과는 다시 전송할 수 없다. [에이전트 수정 규약](../../backend/app/schemas/agent.py) · [대기열 편집](../../backend/app/services/conversation_run_queue_mutations.py) · [입력의 분기](../../backend/app/services/conversation_run_queue_claim.py) · [동일 요청 판정](../../backend/app/services/conversation_run_queue_payload.py) · [재시도 검증](../../backend/tests/test_ag_ui_retry.py)

### 저장된 명령과 이전 실행기의 복구

워커 명령은 사용 목적과 실행 식별자에 묶어 봉인한다. 이전 형식은 목적별 키로 열어 다른 용도의 암호문을 명령으로 받아들이지 않는다. 전달 때 현재 실행 권한을 재확인하되 멤버십이 끝나도 정확히 일치하는 미결 영수증은 닫을 수 있다.

구버전에서 수락한 자식 입력에 발행 작업이 빠졌으면 기존 실행과 연결해 복원한다. 이전 SSE 입력은 수락 당시 실행기와 메시지 형식으로 기동한다. 롤백 중 기존 워커는 API의 최신 라우팅을 알 수 없어 후속 실행 접수는 API의 큐 복구가 맡는다. [봉인 명령 검증](../../backend/tests/test_ag_ui_delivery_envelope.py) · [지연 전달](../../backend/app/services/ag_ui_deferred_delivery.py) · [이전 입력 복원](../../backend/app/services/conversation_run_queue_launch.py) · [큐 워커](../../backend/app/services/conversation_run_queue_worker.py)

### 실행 소유자의 취소 확인과 복구 권한

하트비트는 스케줄러 리더 밖에서도 갱신하고 등록된 실행 소유자만 승인 대기 상태와 실제 중단을 확인한다. 소유자가 승인 대기를 커밋한 뒤 응답을 잃어도 종료할 수 있다. 대기자는 다른 세션에서 읽으므로 시작 전 취소는 먼저 커밋해 알리고 슬롯을 쓰지 않는다. 대리 정리도 소유자와 같은 취소 결과·빈 측정 기록을 남기며 룸의 원래 입력 청구는 보존한다.

복구는 대화와 실행 순서로 잠그고 소유 세대와 하트비트를 다시 확인한다. 새 인수를 중단해도 기존 세대는 전용 복구 경로가 처리한다. 하트비트나 종료 커밋을 확인하지 못하면 로컬 자원을 정리하되 다음 작업을 예약하지 않는다. 인수 시 현재 주체와 구성은 다시 확인하고 원본 입력·첨부는 보존한다. 준비 리스는 구체화 잠금 전에 실행을 허가한다. 예약 후 실패하거나 활성화 뒤 취소되면 해당 실행과 리스를 정리한다. 리스나 권한을 잃은 배정은 기존 잠금을 풀고 종료 전용 경로에서 소유권만 확인해 닫는다. [소유자 승인 대기](../../backend/app/services/agent_execution_runtime.py) · [종료 공개 시점](../../backend/app/services/conversation_run_creation_persistence.py) · [시작 전 취소](../../backend/app/services/conversation_run_cancellation_recovery.py) · [하트비트 실패](../../backend/app/services/conversation_run_execution.py) · [종료 전용 복구](../../backend/app/services/conversation_run_prepared_recovery.py) · [리스 시작](../../backend/app/services/prepared_conversation_start.py)

### 대화 입력과 자식 작업의 잠금 순서

큐를 쓰거나 청구할 때는 대화를 먼저 잠그고, 실행과 입력이 함께 필요하면 실행을 먼저 잠근다. 자식 실행을 만드는 워커는 부모·자식 대화를 같은 정렬 순서로 잠근다. 독립 작업의 취소와 다음 입력 청구는 같은 작업 행부터 잠그고 수락이 끝날 때까지 유지해 취소 후 자식이 시작되는 일을 막는다. 실패한 입력의 종료 기록은 앞선 잠금을 풀고 새 세션에서 같은 대화를 잠가 처리하며 호출자에게 필요한 실행 식별자는 보존한다. [큐 승격](../../backend/app/services/conversation_run_queue_promotion.py) · [자식 실행](../../backend/app/services/agent_execution_runtime.py) · [작업 취소와 청구](../../backend/app/services/conversation_run_queue_claim.py) · [입력 시작 실패](../../backend/app/services/conversation_run_queue_launch.py)

### 과거 대화 검색과 개인 내보내기의 권한

과거 대화 검색은 공개를 허용한 일반 대화로 제한해 숨긴 작업과 보조 대화가 다른 실행에 노출되지 않게 한다. 개인 내보내기는 해당 실행에서 확정된 정책 판정을 사용한다. 미완료 턴이나 별도 저장된 미리보기·측정값은 최종 열람 판정을 대신할 수 없다. [과거 대화 범위](../../backend/app/services/conversation_agent_context.py) · [내보내기 판정](../../backend/app/services/chat/transcript.py)

### 승인·독립 작업 알림의 수신 확인

승인 알림은 대화 재개 및 목표 변경과 순서를 맞추고 원래 수락된 전이에 알림이 실제로 빠진 경우에만 수신 권한을 확인해 복구한다. 독립 작업의 완료 알림은 종료된 물리 실행을 특정한다. 승인 복구는 대상 식별자를 순회하되 체크포인트는 소유자 범위에서 확인하여 한 회사의 장애가 다른 회사의 배달을 막지 않게 한다. 알림을 끈 뒤에는 새 의사를 만들지 않고 이미 커밋한 전이는 처리한다. 배달 시도와 롤백된 알림 쓰기를 구분해 재시도 때 벨이 중복되지 않게 한다. [승인 알림 검증](../../backend/tests/test_chat_notification_approval.py) · [알림 대기열 검증](../../backend/tests/test_chat_notification_outbox.py) · [독립 작업 알림](../../backend/app/services/independent_job_notifications.py)

### 목표 판정과 자동 연속 실행

목표 달성의 증거는 정확한 문서 URL과 자료를 만든 실행 영수증을 대조한다. 출처가 없는 이전 영수증은 다시 평가한다. 최신 접수 시도, 선택한 이력, 현재 목표 기준이 일치해야 증거를 사용하므로 실행 중 기준을 바꾸면 새 작업이 필요하다. 자동 연속 실행을 예약하거나 판정할 때 실제 사용자의 대기 입력을 우선한다. 에이전트 지시는 이 우선권을 받지 않는다. 자동 입력의 연속 실행 한도는 부모 대화에서 계산해 부모의 지시만 받는 독립 작업에 중복 적용하지 않는다. [증거 출처](../../backend/app/services/conversation_goal_evidence.py) · [판정 기준](../../backend/app/services/conversation_goal_service.py) · [우선순위 검증](../../backend/tests/test_conversation_goal_worker.py) · [자동 입력 한도](../../backend/app/services/conversation_run_queue_claim.py)

### 독립 작업의 재개 계보와 중단

독립 작업은 원격 권한을 확인한 뒤 부모를 잠그고 같은 수락이 있었는지 먼저 검사한 다음 열린 작업 한도를 적용한다. 알림도 권한 확인 뒤 현재의 로컬 자격을 잠근다. 부모의 추가 지시로 작업이 다시 열릴 수 있고 승인 때 물리 실행도 바뀌므로, 원래 도구 호출에서 이어진 계보를 중복 없이 따라가 같은 스냅샷에 속하는 최근 재개로 상태를 판단한다. 승인으로 중단된 물리 실행에는 승인 요청을 철회하고 작업에 취소 의사를 남겨 먼저 수락된 재개가 실행되지 않게 한다. [수락 순서](../../backend/app/services/independent_jobs.py) · [실행 계보](../../backend/app/services/independent_job_runs.py) · [취소](../../backend/app/services/independent_job_cancellation.py)

### 준비 리스에서 실행할 수 있는 입력

준비된 실행에서 셸 실행을 허용하려면 작업을 해당 스냅샷과 실행 루트 안에 가둘 수 있어야 한다. 대화 압축은 도구 내부의 추가 모델 요청에도 리스의 전송 허가가 필요하다. 스킬 스크립트는 실행 시점의 설치 디렉터리·자격증명·네트워크를 사용하므로, 스냅샷에 고정된 스킬과 그 실행 권한을 적용할 수 있을 때까지 허용하지 않는다. [도구별 실행 정책](../../backend/app/agent_runtime/tool_access_policy.py)

준비 리스에는 동결한 구성과 해당 실행의 비밀값만 전달한다. 첨부를 실시간으로 읽거나 사용자 연결·승인 인터럽트·루트의 단계 출력 스키마가 필요한 경우 일반 실행기를 선택한다. 다른 세션을 열어야 하는 과거 대화·백그라운드 도구와 메모리 쓰기도 리스에 설치하지 않는다. 동결된 입력만으로 보장할 수 없는 동작을 준비된 그래프가 부분적으로 실행하지 않게 한다. [리스 구성과 대체 실행기](../../backend/app/services/prepared_conversation_start.py)

### 룸 인터럽트와 결과 미상의 실행

룸 작업을 재개할 때는 중단된 물리 실행에 연결한 별도 입력을 사용한다. 원래 배달 입력을 다시 소비하지 않고, 결정한 답은 재개 대기 동안만 보관한다. 승인 알림 게시에 실패하면 물리 인터럽트를 보존하고 배정 슬롯을 반환해 다시 관찰할 수 있게 한다. 중지 시 전달하지 못한 지시는 영수증을 남기고 후속 재개에서 소비하지 못하게 한다.

룸 실행은 체크포인트 재개 가능 여부와 별도로 소유 세대를 기록한다. 종료 상태는 물리 시도마다 한 번만 소비하고, 인수 전에는 예산 거절과 이전 외부 효과를 확인한다. 다음 워커가 시작하기 전에 세대와 복구 횟수를 확정한다. 호출 뒤 기록을 남기지 못했을 가능성이 있으면 결과 미상으로 보존한다. 실패 정리나 재시도 취소도 이 불확실성을 없애지 못하므로 새 시도에는 원 결과에 대한 요청자의 판단을 담은 영속 명령이 필요하다. [룸 재개 입력](../../backend/app/models/room_work_execution.py) · [승인 관찰](../../backend/app/services/room_assignment_interrupt.py) · [워커 인수](../../backend/app/services/conversation_run_recovery.py) · [결과 미상 제어](../../backend/app/services/room_task_controls.py) · [미전달 지시](../../backend/app/services/room_work_stop.py)

### 룸 게시물·작업 수락과 리비전

게시물과 작업 요청·큐 입력은 같은 시점에 보이게 하며, 병렬 실행은 어느 워커도 시작하기 전에 작업 식별자를 모두 저장한다. 물리 실행을 수락할 때마다 그 트랜잭션에서 권한을 확인한다. 모델이 참여하는 라우팅에서는 원본 게시물과 수동 선택 경로를 먼저 확정해 모델 오류나 후속 예산 거절 뒤에도 요청자가 진행할 수 있게 한다. 오류 메시지에는 프롬프트를 싣지 않는다.

명령의 동일성은 기존 영수증과 같은 방식으로 판정하고 생략한 선택 필드와 빈 목록을 구별한다. 이미 처리된 요청이어도 스레드·개인 대기 참조를 반환하기 전에는 편집과 같은 잠금 아래 확인한다. 메시지를 편집해도 실행이 소비한 입력과 버전은 보존한다. 재시도 동의는 그 리비전에만 적용하며, 삭제한 내용을 새 실행에 넘기지 않는다. [병렬 수락](../../backend/app/services/room_collaboration.py) · [라우팅](../../backend/app/services/room_request_routing.py) · [명령 재시도](../../backend/app/services/room_commands.py) · [리비전 보존](../../backend/app/services/room_message_versions.py)

### 룸 명령의 거절·복구와 보충 입력

룸 명령과 실행 종료 관찰자가 서로 다른 잠금을 보유한 채 만나면 역순으로 기다리지 않는다. 종료·정지·검토 의사를 저장하고 별도 트랜잭션에서 정상 순서로 정리한다. 명령 복구는 다음 시도 시각을 먼저 확정하고 요청자 권한을 다시 확인한다. 권한을 잃었으면 아직 미결인 명령만 닫아 경쟁 요청의 수락을 덮지 않는다.

물리 실행 삽입 뒤 예산이 거절되면 해당 청구를 롤백하고 그 배정만 정산한다. 룸 잠금 아래 원 수락과 미결 입력을 대조하고 활성 실행이 없는지 확인한다. 일시적 장애는 같은 입력으로 재시도하고, 영구적인 정책 변경은 새 명령을 요구한다. 정리 중에는 실행 권한이나 키를 발급하지 않는다. 새 실행 직전에 현재 정책을 검사하고 예산 거절로 입력을 소비한 배정은 다시 큐에 넣지 않는다.

보충 지시의 순서와 입력은 수락 시 재확인하고 새 요청자의 명령을 실제로 소비한 사실을 물리 청구에 기록한다. 예전 지시의 상속이나 배정을 다시 연 것만으로 자동 실행 한도를 초기화하지 않게 한다. [잠금 경합 정리](../../backend/app/services/room_followup_review.py) · [명령 복구](../../backend/app/services/room_work_command_recovery.py) · [거절 정산](../../backend/app/services/room_input_denial.py) · [실행 전 확인](../../backend/app/services/room_work_dispatch_denial.py) · [보충 지시 소비](../../backend/app/services/room_terminal_supplements.py)

### 트리거 실행 대상과 스케줄러 리더

일반 트리거와 워크플로는 전용 프롬프트·모델이 필요한 프로필을 실행 대상으로 제공하지 않는다. 그런 경로에서 조회하면 없는 에이전트와 같은 응답을 돌려준다. 승인 대기 중인 트리거는 다음 실행을 막고 같은 실패가 이어지면 사유를 한 번만 알려 실행과 알림의 중복을 막는다. 리더가 아닌 프로세스는 저장된 다음 실행 시각을 사용한다. 자체 스케줄러 상태만으로 리더의 다음 발화 시각을 알 수 없기 때문이다. [트리거 실행 대상](../../backend/app/services/trigger_control_service.py) · [중복 실행과 통지](../../backend/app/services/trigger_dispatch_block.py) · [다음 실행 시각](../../backend/app/services/trigger_schedule_service.py)

## 외부 효과와 파일의 복구 기준

### 워커 선택과 실행 인계

실행 장소를 정할 때는 현재 워커가 하트비트로 알린 작업 버전을 확인한다. 보호 정책을 적용한 입력은 해당 버전을 지원하는 워커만 받는다. 배포 설정이 바뀌어도 이미 워커에 넘긴 작업은 처리 가능한 워커나 유효한 임대가 있으면 기존 소유자에게 남긴다. 구버전 API가 접수한 입력에는 작업 행이 없을 수 있어 복구 시 입력과 작업 양쪽을 조회한다.

직접 채팅 중 인계 대상으로 등록된 실행만 전용 하트비트와 복구 주기를 쓴다. 일반 실행의 만료와 워커 임대는 각각의 기준을 따른다. 워커 이름은 재시작 뒤에도 같을 수 있어 지시 수신·확인에는 현재 소유 세대가 필요하다. 하트비트가 끊긴 것만으로 다음 입력을 시작하면 두 실행이 겹칠 수 있다. 소유자가 중지를 확인하거나 워커에 전달되지 않았음이 확인된 뒤 후속 입력을 보낸다. [실행 장소 선택](../../backend/app/conversation_runs/site.py) · [워커 호환성](../../backend/tests/test_conversation_run_jobs.py) · [중지 확인](../../backend/tests/test_conversation_run_queue_worker.py) · [소유 세대](../../backend/tests/test_steer_recovery_owner_fence.py)

### Agent API의 동기 응답과 승인 대기

워커 작업을 기다리는 시간이 지나면 기본 Agent API는 실행 ID와 진행 상태를 반환해 호출자가 결과를 다시 조회할 수 있게 한다. 호환 API는 그 프로토콜의 시간 초과 응답을 반환한다. 외부 작업에 사람 승인이 필요하고 차단하도록 구성한 API 호출은 준비된 리스를 잡고 기다리지 않고 차단 결과를 반환한다. 승인 없이 호출할 수 있는지는 해당 위험 등급에 적용되는 회사 정책에 따른다. [워커 대기 처리](../../backend/app/agent_api/run_jobs.py) · [API 승인 정책 사례](../../backend/tests/authz/prepared_agent_api_testkit.py)

### MCP 게이트웨이의 외부 연결

게이트웨이를 켜면 외부 서버의 주소 해석과 연결은 런타임 릴레이가 담당한다. 릴레이 장애를 직접 연결로 우회하면 같은 배포에서도 다른 네트워크 경계로 요청이 나가므로 해당 호출은 실패 처리한다. 백엔드는 목적지와 헤더를 보호한 릴레이 전용 토큰을 발급하고 런타임은 이를 별도로 확인한다. 사용자 세션 서명 키나 업스트림 자격 증명을 토큰 소지자에게 넘길 필요가 없다. [게이트웨이](../../backend/app/mcp/gateway.py) · [릴레이](../../mcp-runtime/moldy_mcp_runtime/relay.py)

### MCP 재탐색과 승인 규칙

재탐색 때 도구가 보이지 않아도 마지막 발견 시각과 등록 행을 유지한다. 연결한 에이전트가 도구 참조를 잃지 않도록 하기 위해서다. 정의가 바뀌면 기존에 승인한 정의를 계속 사용하고 관리자가 본 버전에 한해 변경을 승인한다. 위험도 판정에는 승인한 정의의 프로토콜 필드명과 값을 그대로 사용한다.

승인 규칙은 등록 자원의 키로 찾는다. 예전 이름 기반 규칙이 여러 도구와 일치하면 강화는 모두에 적용할 수 있지만 완화는 대상이 하나로 식별될 때만 적용한다. 같은 이름의 신규 도구에 과거 승인이 잘못 이어지지 않게 한다. [정의 심사](../../backend/app/mcp/review.py) · [재탐색](../../backend/tests/test_mcp.py) · [도구별 승인](../../backend/tests/test_tool_approval_modes.py)

### 도구 등록값과 호출 인자

도구를 등록할 때 작성자가 고정할 설정과 모델이 실행할 때 채울 인자를 구분한다. 호출 인자는 모델의 인자 스키마에 포함하고 생성 폼에서는 생략할 수 있게 한다. 그래야 질의나 목적지가 실행마다 다른 도구를 한 번 등록해 재사용할 수 있다. [도구 필드](../../frontend/src/lib/types/credential.ts) · [등록 계약](../../backend/tests/test_tools.py)

### 설치 중지와 구버전 설정 응답

설치 전체의 긴급 중지와 조직별 사용 설정은 적용 범위가 다르다. 보충 지시 접수나 새 압축 아카이브 기록을 중지해도 이미 저장한 기록은 보존한다. 룸의 설치 중지는 기존 기록 열람도 닫으므로 조직을 읽기 전용으로 돌릴 때는 조직의 룸 기능을 끈다.

받은편지함은 별도 설치 스위치를 우선하고 구버전 응답에서는 대화 간 메시징의 운영자 중지 사유를 확인한다. 조직이 대화 간 요청을 꺼도 하위 작업 결과는 도착할 수 있다. 보충 지시 첨부는 서버가 지원을 명시해야 연다. 반대로 제한의 활성 여부가 없는 구버전 응답은 종전처럼 제한이 적용되는 것으로 읽는다. 저장된 선택을 보고하지 않은 응답을 사용자의 명시적 설정으로 취급하지 않는다. [설치 설정](../../backend/app/config.py) · [기능 조회](../../frontend/src/lib/hooks/use-feature-settings.ts) · [설정 응답](../../frontend/src/lib/types/feature-settings.ts)

### 실행 증명과 트랜잭션의 수명

직접 호출과 호환 진입점 모두 표준 실행 권한 증명을 획득하거나 같은 트랜잭션의 증명을 사용한다. 워커는 작업마다 권한 판정 캐시를 새로 열어 직전 작업의 허가를 물려받지 않는다. 큐 인수는 생명주기 잠금 다음에 대화와 입력을 잠그고, 실행 마커와 실행 중 상태를 커밋한 뒤 리스를 활성화한다. 다른 대상의 증명이 필요하면 트랜잭션을 끝내고 잠금 순서를 처음부터 따른다. 룸 배정 이벤트 역시 배정 행을 잡은 상태에서 명령 경로의 앞선 행을 외래 키 검사로 다시 잠그는 구조를 피한다.

공급자나 도구에 요청하기 전에 권한 검사 트랜잭션을 끝낸다. 네트워크 응답을 기다리는 동안에도 회사 정지를 처리할 수 있고 다음 호출은 새 상태로 판단한다. [호환 진입점](../../backend/tests/authz/test_run_creation_proof_consumers.py) · [입력 인수](../../backend/tests/authz/test_prepared_queue_entry.py) · [배정 이벤트](../../backend/tests/integration/test_room_assignment_status_outbox.py) · [회사 정지](../../backend/tests/authz/test_platform_tenant_suspension_integration.py)

### 준비된 리스의 호환 범위

자기 클라이언트로 직접 호출하는 OpenAI moderation 미들웨어는 리스의 호출 통제 범위에 들어오지 않으므로 기존 실행 경로로 전환한다. 구버전 리스에 도구 권한 맵이 비어 있으면 그 맵과의 비교만 생략한다. 도구 설명과 실제 등록 목록은 여전히 일치해야 한다. [리스 호환성](../../backend/tests/authz/test_lease_tool_denials.py) · [미들웨어 실행 경로](../../backend/tests/authz/test_prepared_chat_entries.py)

### 재개·인계 시 작업 주체 확인

승인 재개는 원래 실행의 참여자·사용자·자격 증명 모드·정책을 따른다. 같은 사용자가 실행해도 고정 계정과 개인 계정의 권한은 다를 수 있다. 새 분기는 현재 정책으로 별도 접수한다. 위임 작업의 이력·결과·알림을 열 때는 원래 요청과 재개 계보, 현재 권한을 함께 확인한다. 에이전트 소유권이나 같은 대화에 나중에 쓴 메시지로는 그 작업의 비공개 결과를 읽을 수 없다.

인계자가 가진 리스는 어떤 실행을 검사할지 정하는 근거다. 후속 실행이나 결과 쓰기는 원래 요청자·실행·허용된 재시도 명령에 다시 연결해 판단한다. 실행 권한이 이미 회수됐어도 시스템은 보호된 입력을 다시 열지 않고 생명주기 정보만으로 미실행 작업의 취소를 마무리할 수 있다. [하위 작업 승인](../../backend/tests/authz/test_child_task_authorization.py) · [결과 조회](../../backend/tests/test_independent_child_read_scope.py) · [취소](../../backend/tests/authz/test_private_queue_scope_integration.py) · [인계 계약](../../scripts/rooms_contract/system_outputs.py)

### 보충 지시의 접수 시점과 회차

입력을 처음 넘기는 함수가 발신자·입력 필드·도착지를 확정해 검사한다. 저장한 큐의 전달·완료·표시와 승인 재개는 원래 접수 기록을 사용한다. 룸에 추가 지시를 전달하려면 원래 실행의 접수 시점과 실제 전달 시점에 모두 허용돼야 한다. 재구성한 룸 실행에서는 일반 대화의 개인 지시 저장소를 제거한다. 함께 전달할 지시는 출처를 전부 확인해야 하며, 증거가 없는 행을 빼고 나머지만 전달해 전체 접수로 기록할 수 없다.

자동 대화의 회차는 사용자가 접하는 대화에서 센다. 부모의 숨은 하위 작업 요청과 결과는 사용자 입력 순번을 올리지 않는다. 승인이 반복되어도 같은 회차로 세며 과거 기록에서는 재개 출처로 이를 확인한다. 발신자에게 결과를 돌려줄 때도 고정 깊이에서 끊지 않고 원래 요청까지 찾는다. 목표를 새로 시작할 때는 기존 지시의 수신 순번을 기준으로 삼아 직전 실행의 이월이 늦어져도 이미 받은 지시를 새 목표에 적용하지 않는다. [입력 접수 경계](../../backend/tests/test_conversation_gate_boundary.py) · [룸 지시 허용](../../backend/tests/rooms/test_room_held_followup.py) · [출처 검증](../../backend/tests/rooms/test_system_supplement_authority.py) · [승인 연쇄](../../backend/tests/integration/test_conversation_message_replies.py) · [목표 시작 순번](../../backend/tests/test_goal_steer_queue_denial.py)

### 하위 작업의 대기와 동시 실행

백그라운드 하위 작업에 대해 부모가 결과를 받을지, 도착한 추가 지시를 다음 단계에서 받을지 중단 후 재시작할지 정할 수 있다. 부모가 후속 실행을 하지 않아도 사용자는 결과 통지를 받을 수 있다.

승인 대기는 실행 슬롯을 반납하지만 미완료 작업 수에는 포함된다. 완료된 작업을 다시 여는 요청도 미완료 한도를 확인한다. 승인을 받은 작업은 실행 중인 작업을 밀어내지 않고 다음 빈 슬롯을 신규 작업보다 먼저 받는다. 실행 제한 시간은 슬롯을 받은 때부터 계산해 사람의 응답 대기를 실행 시간에서 제외한다. [하위 작업 정책](../../frontend/src/lib/types/runtime-policy.ts) · [슬롯 배정](../../backend/app/async_tasks/slots.py) · [미완료 한도](../../backend/tests/test_async_task_turns.py)

### 외부 호출 결과가 불명확할 때의 복구

워커 정리가 실행을 종료해도 외부 작업의 중지가 확인되는 것은 아니다. 결과가 불명확하면 중지 확인 전까지 재배정을 보류한다. 룸 뉴스는 읽기 요청이라도 이미 전송했는지 판정할 수 없으면 재개 때 다시 보내지 않는다. 복구가 재실행 가능 여부를 판단할 때도 화면의 도구 이름 대신 실제 구현과 실행 증거를 확인한다. 사용자 도구가 내장 도구와 같은 이름을 가질 수 있기 때문이다. [룸 작업 복구](../../backend/tests/rooms/test_room_work_command_recovery.py) · [룸 뉴스](../../backend/tests/rooms/test_room_news_dispatch.py) · [도구 실행 증거](../../backend/tests/test_chat_recovery_tool_receipts.py)

### 도구 호출의 재개와 검색 비용

예약 실행이 채팅을 통해 다시 들어와도 날짜 계산에는 최초 예약 시점과 저장된 도구 버전을 쓴다. 연결 대기를 소비할 때는 기존 승인 대기 기록도 같은 트랜잭션에서 바꾼다. 이전 회차의 누락된 도구 결과를 복원할 때는 호출을 요청한 답변과 호출 ID를 함께 확인한다. 새 질문의 활동에는 과거 호출을 더하지 않고, 승인 재개에서는 아직 처리할 호출을 유지한다. 결과가 불명확한 검색의 경고는 다음 질문이 끝나도 원래 답변에 남는다.

검색은 인자 검증 과정에서 모델이 지정한 연결이나 지원하지 않는 기간이 사라지기 전에 요청을 거절한다. 기간을 누락하면 승인한 범위보다 넓은 유료 검색이 실행될 수 있다. 두 대화가 마지막 한도를 놓고 서로 기다리지 않도록 에이전트보다 조직의 한도를 먼저 잠근다. [검색 인자 검사](../../backend/app/tools/definitions/search_transport.py)와 [조직별 잠금 순서](../../backend/app/services/search_credentials.py)를 따른다.

게이트웨이가 반환한 비용은 스트림 조각을 합칠 때도 정밀도를 유지하도록 USD의 1억분의 1 단위 정수로 전달한다. 표시용 이벤트에 가격이 없을 때는 실제 호출 영수증의 수와 입력·출력 토큰 쌍이 모두 맞는지 확인한 뒤 합산한다. 후속 질문 제안은 별도 호출로 정산한다. [게이트웨이 금액 보존](../../backend/app/agent_runtime/gateway_cost.py)과 [실행별 집계](../../backend/app/agent_runtime/run_metrics.py)에 같은 기준을 적용한다.

설치 계획에서는 같은 이름의 자원도 식별자와 권한 범위가 다르면 구분한다. 게시 시 작업 종류를 확인할 수 없는 외부 도구에는 쓰기·전송·삭제 가능성도 표시한다. 설치 확정 시 서버가 의존성 행을 잠그고 검사 증거를 대조해야 한다. 중첩된 스킬도 대상이며 클라이언트가 보낸 값만으로는 [설치 계획](../../backend/app/marketplace/dependency_plans.py)을 확정할 수 없다.

### 접수된 입력과 증거의 결합

이전 쓰기 경로가 비워 둔 룸 입력 버전은 같은 룸과 원래 요청 메시지의 버전으로 한 번만 채운다. 이미지 원본을 외부 설명 모델로 보낼 수 있는지도 그 입력을 접수한 정책과 다이제스트로 확인한다. 대기 중 정책을 켜도 이전 입력에 전송 권한이 새로 생기지 않는다.

시스템이 발급한 식별자는 실제 발급한 필드와 형식을 함께 확인해 다른 종류의 입력에 같은 예외가 적용되지 않게 한다. 저장하는 재개 명령과 자격 증명도 암호화 용도를 별도로 인증한다. 회사·사용자·행 식별자가 같아도 두 종류의 데이터를 서로 대신해 읽을 수 없어야 한다. [과거 입력 버전](../../backend/tests/integration/test_room_journal_migration.py) · [이미지 접수](../../backend/tests/test_image_description_admission.py) · [필드 식별](../../backend/tests/test_conversation_gate_native_fields.py) · [저장 용도 구분](../../backend/tests/test_ag_ui_delivery_envelope.py)

### 파일 버전과 원본 실행의 추적

저장 객체의 키에는 쓰기마다 고유한 값을 넣는다. 경쟁하던 쓰기 하나가 롤백되면 같은 논리 버전 번호가 다시 나올 수 있어 버전 번호만으로는 먼저 커밋한 파일을 보호할 수 없다. 룸 파일 내보내기·삭제는 파일 소유 기록을 확인한다. 회사 디렉터리와 객체 저장소가 겹칠 수 있고 예전 저장소도 남을 수 있어 현재 설정 경로만으로 소유 범위를 판단할 수 없다.

목표 파일의 이력 링크는 실제로 전달한 실행에서 나온 기록을 가리킨다. 현재 분기의 최신 아카이브나 같은 실행 메타데이터를 가진 재생 체크포인트를 선택하면 다른 응답을 원본으로 보여줄 수 있다. [객체 버전](../../backend/tests/test_artifact_storage.py) · [룸 파일 수명](../../backend/tests/rooms/test_room_file_retention.py) · [목표 이력](../../backend/tests/test_goal_history_reference.py)

### 스킬 작업 공간의 재사용과 파일 접근

작업 공간 재사용은 해당 설치에서 측정한 스킬 패키지에만 연다. 나머지는 호출별 환경을 사용한다. 쓰기가 끝났는지 확인할 수 없는 샌드박스도 재사용 대상에서 빼고 같은 대화의 다음 호출에는 새 환경을 준다.

Deep Agents는 일치하는 규칙이 없을 때 파일 접근을 허용하므로 허용한 실행 경로 바깥과 공용 업로드 저장소는 명시적으로 닫는다. 스킬 사본의 루트는 스크립트의 홈이기도 하므로 최상위 숨김 항목은 홈 설정으로 보호하되 패키지 내부의 숨김 항목은 스킬 읽기 규칙을 따른다. 서버가 쓰는 미리보기 캐시는 대소문자를 구분하지 않는 볼륨에서도 쓰기가 차단돼야 한다. 재개에 필요한 이전 실행의 자료는 대화와 실행 주체가 모두 같을 때 읽을 수 있다. [재사용 적격성](../../backend/app/services/goal_sandbox_profile.py) · [미확인 샌드박스](../../backend/tests/test_goal_sandbox_leases.py) · [파일 접근 규칙](../../backend/tests/test_filesystem_permissions.py)

### 작성 중인 파일과 업로드 응답

빈 초안과 전송 전 첨부는 사용자가 작성 중일 수 있다. 정리는 양수인 보존 기간이 지난 대상만 수거하고 0 이하의 설정은 오류로 처리한다. 조건에 맞는 첨부는 데이터 행과 파일을 함께 정리한다.

업로드 응답은 MIME을 정규화한 뒤 미리보기를 허용한 형식만 화면에서 직접 연다. HTML·SVG·평문을 비롯한 나머지는 다운로드로 보내고 브라우저의 형식 추측을 막아 사용자가 올린 내용이 서비스 화면의 코드로 실행되지 않게 한다. [초안 정리](../../backend/tests/test_draft_conversation_gc.py) · [첨부 정리](../../backend/tests/test_orphan_attachment_gc.py) · [다운로드 응답](../../backend/tests/test_uploads_router.py)

### 룸 사용량의 청구 주체와 정산 중 삭제

룸 사용량은 요청자에게 청구한다. 고정 계정과 개인 계정 중 어느 쪽을 사용했는지는 접수 시 확정한 자격 증명 주체로 별도 기록하며, 승인 후 에이전트 설정이 바뀌어도 유지한다. 에이전트·모델별 비용도 조회자의 청구 기록에서 집계해 공유 에이전트의 다른 요청자 비용이 섞이지 않게 한다. 계정 삭제가 처리 중인 정산과 충돌하면 체크포인트를 지우기 전에 양보하고 정산 뒤 다시 처리해 요청별 합계를 보존한다. [재개 시 사용량 귀속](../../backend/tests/test_room_physical_usage.py) · [사용량 집계](../../backend/tests/test_usage_aggregate.py) · [정산 중 삭제](../../backend/tests/integration/test_room_usage_erasure.py)

### 룸 명령의 입력과 확인 응답

클라이언트는 서버와 같은 유니코드 코드 포인트 단위로 명령 본문 길이를 확인한다. 같은 이모지가 포함된 입력을 한쪽에서만 거절하는 일을 방지한다. 순환 배정 확인 응답에서 후임자는 배정이 실제로 적용됐을 때부터 표시한다. 대기와 거절에서는 기존 배정 또는 미배정 상태를 유지해야 사용자가 아직 일어나지 않은 변경을 완료로 보지 않는다. [룸 명령 계약](../../packages/room-client/src/room-command.ts)

### 일반 채팅의 공통 실행 규격 v1 기본 적용 (S0-1)

개인과 회사의 일반 UI 채팅은 새 요청부터 v1을 쓴다. 기존 회사의 기본값 보존 설정과 관계없이 회사·조직의 `chat.execution_contract` 명시적 거부가 우선한다. 이미 접수한 입력과 승인 재개, 복구는 저장한 버전을 유지한다. 룸, 외부 API, 트리거, 워크플로의 접수 정책은 그대로다. 준비된 실행에서 도구·스킬·위임 영수증을 보장할 수 없으면 리스 생성 전에 일반 실행기를 선택하고 v1 검사를 유지한다.

- 적용 전 DB에 `i118_execution_contract`가 포함되어 있는지 확인하고 웹과 워커의 버전을 맞춘다. `EXECUTION_CONTRACT_MODE=enforce`가 기본이다. `EXECUTION_CONTRACT_TRIALS`를 생략하면 전체, 빈 객체면 대상 없음, 회사별 조직 ID 목록을 주면 해당 조직만 대상이다. 회사 화면의 적용값은 대상 조직이 하나라도 있는지를 반영하며 조직 화면에서 개별 적용 여부를 확인한다.
- 신규 접수만 이전 방식으로 돌리려면 회사 또는 조직 설정을 끈다. `off`는 신규 접수에 이전 방식을 쓰고 `observe`는 접수 판단만 비교한다. 두 모드 모두 기존 v1 전송은 보류한다. 긴급 정지에는 `EXECUTION_CONTRACT_STOPPED=true`를 쓴다. 중단한 v1 요청을 다른 경로로 다시 보내지 않는다. [조직별 잔여 건수](../../backend/app/services/execution_contract/operations.py)를 확인하고 미확정 전송은 원본 증거로 대조한다. 사용 중인 스키마는 내리지 않는다.
- 동일 에이전트의 병렬 위임은 참여자 경로 안에서 하위 에이전트, 체크포인트 네임스페이스, 부모 호출 ID로 구분한다. 추가 지시 설정이 바뀌어도 도구와 모델 영수증은 같은 위임을 가리킨다. 구버전 영수증의 소속 경로를 증명하지 못하면 자동으로 다시 전송하지 않는다.
- [평가 어댑터](../../backend/app/services/execution_contract/evaluation.py)는 사용자가 소유한 실행 중 평가에 한정한다. 호출마다 새 트랜잭션에서 권한·버전·예산을 검사하고 전송 권한을 커밋한 뒤 한 번만 호출한다. 종료할 때 미확정 전송의 예약액을 유지한다. D가 동의와 워커 연결을 구현하기 전까지 유료 평가와 외부 전송을 자동으로 시작하지 않는다.
