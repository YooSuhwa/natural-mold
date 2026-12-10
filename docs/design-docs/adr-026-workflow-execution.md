# ADR-026: Workflow Execution on Step Rows, in the Job Worker

- Status: Accepted (2026-11-09)
- Date: 2026-11-09
- Decision owners: Moldy runtime, approvals and authorization boundaries
- Source: Moldy feature plan v2, item 23 (22.9 "워크플로 1차 핵심");
  `docs/exec-plans/active/workflow-plan.md` (decisions Q1–Q9); PRs #384–#395 and W4b

## Context

A workflow chains agents the person already built in a fixed order: the outer flow (order,
what each step receives, branches, approvals, failure) belongs to the workflow, and inside an
agent step the agent runs with its own tools and policies. This differs from subagents,
where the model chooses to delegate while it runs. The first version needed seven node kinds
(start, agent, rule decision, approval, transform, output, fail), a run that survives a
worker restart without running an agent step twice, and approvals that wait for days.

## Decision

### 1. A versioned definition with structured references

A workflow has one draft (`draft_definition`, `draft_revision`; a stale save is 409) and
immutable published versions (`workflow_versions`). The definition is
`moldy.workflow.v1` (`app/workflows/definition.py`): templates are lists of segments
(`{"text"}` or `{"ref": {"node", "path"}}`), never expressions, so renaming a node cannot
break a reference. Publishing runs the server checks (`app/workflows/checks.py`): one start,
an end, no cycles, every branch exit wired, approvals with a time limit, references only to
nodes that come before on **every** path (`ref_not_upstream`), agents that exist, are not
archived, are runnable by the owner and have a model with tool calling. Values passed to an
agent are wrapped as data, not instructions (`app/workflows/values.py`).

편집기는 단계 참조를 텍스트로 편집하되 초안에는 구조화된 조각으로 저장한다. 필드 편집을 마칠 때 한 번 반영해 실행 취소도 한 번에 되돌린다. 발행된 버전은 불변이므로 버전 ID로 조회한 결과를 계속 재사용하고 새 발행에서 목록을 갱신한다. [참조 편집](../../frontend/src/features/workflows/components/field-editors.tsx) · [버전별 조회](../../frontend/src/lib/hooks/use-workflows.ts)

### 2. Agents are pinned by fingerprint (Q1 C)

Publishing stores, per agent node, the agent id and a hash of every agent column and link
row that changes how it runs (`app/workflows/pins.py`; a test fails when a new table that
cascades from `agents` is not classified as pinned or excluded). A run starts only when the
live agents still match (`WORKFLOW_AGENT_CHANGED` otherwise: publish again). Each agent step
also checks, as it starts, that the agent is still there, not archived and runnable by the
runner (`agent_node_issues`); a failed check fails the step with that code.

게시본의 지문에는 에이전트 단계에서 실제로 쓰는 설정만 포함한다. 실행 이력이나 채팅 전용 도구 연결이 바뀌었다는 이유로 같은 워크플로의 시작을 막지 않기 위해서다. 에이전트 구성 변경을 새 실행에 적용하려면 다시 발행한다. [지문 구성](../../backend/app/workflows/pins.py) · [공개 워크플로 연결](../../frontend/src/features/workflows/components/agent-workflow-tools.tsx)

### 3. The run is a list of step rows, advanced by the `workflow.run` job

`POST /api/workflows/{id}/runs` stores a queued `workflow_runs` row and a `workflow.run` job.
The job runs in the job worker (`python -m app.jobs.worker`, Compose `worker`), never in the
API process, so the worker starts the checkpointer and the default hooks itself
(`app/jobs/worker.serve`). The record of progress is the `workflow_step_runs` rows: with no
loops or parallel branches in the first version a run is a single line, so the last finished
step and the branch it chose decide the next node. The outer flow is not a LangGraph graph
and has no checkpoint of its own; a reclaimed job reads the step rows and continues.

An agent step is the envelope of one agent execution: an internal conversation
(`source="workflow"`, hidden from every conversation listing), acceptance through
`accept_owned_execution(source="workflow")`, invoke mode, `run_path="workflow"`, the node's
`output_schema` as structured output, and `run_source=WORKFLOW` for usage. A second
acceptance of the same step is refused by the envelope's `conversation_run_id IS NULL` check.
Workflow steps read the agent's memory and get no memory write tools (Q4,
`memory_paths._ACCESS["workflow"]`).

실행 화면은 상세 내역을 단계 실행 ID로 연다. 같은 노드가 여러 회차에 등장하고 병렬 자식의 위치도 같을 수 있어 노드 이름이나 위치로는 보고 있는 실행을 구분할 수 없다. [실행 상세 화면](../../frontend/src/app/workflows/%5BworkflowId%5D/runs/%5BrunId%5D/_components/run-detail-client.tsx)

### 4. Three kinds of waiting, one inbox

| Stop | Request | Decision |
|---|---|---|
| Approval node | `approval_requests.kind="business"`, no conversation or run id, points at the step; time limit required, expiry takes the rejected exit | approve/reject exit, then a new `workflow.run` job |
| Tool approval inside an agent step | the agent's standard interrupt, `RunOrigin.workflow_*` | the chat resume path; `tool_waits.adapt_resume` restores the node's output format and `waiters.settle` stores the answer |
| Step result unknown | `kind="business"`, action `workflow_unknown_check`, 7 days | approve runs the step again in a new internal conversation (earlier ids kept in `input.previous_attempts`); reject or expiry fails the run with `step_outcome_unknown` |

Every decision is a compare-and-set on the request row, so a duplicate callback is applied
once. Canceling a waiting or unknown run cancels its request.

승인 요청은 해당 실행의 대기 지점으로 조회한다. 실행이 먼저 대기 상태로 보일 수 있어 화면은 승인함 등록과 다른 화면에서 내린 결정을 다시 읽는다. 도구 승인 뒤에는 원래 단계의 출력 스키마와 대기 방식을 복원하고 체크포인트에 남은 마지막 모델 응답의 도구 인자를 검증한다. 출력 형식이 맞지 않으면 한 번 수정을 허용한 뒤 단계를 실패 처리해 후속 단계가 읽을 수 없는 값을 넘기지 않는다. [승인 조회](../../frontend/src/lib/hooks/use-approvals.ts) · [구조화된 출력](../../backend/app/agent_runtime/structured_output.py) · [재개 검증](../../backend/tests/test_workflow_tool_waits.py)

### 5. Recovering an interrupted agent step

에이전트 실행을 수락한 흔적이 없으면 수락을 진행할 수 있다. 수락된 실행의 효과를 확인할 수 없으면 사람의 재실행 결정과 이전 실행 ID를 남긴다. 병렬·반복 묶음은 이미 끝난 자식 행을 보존한 채 이어가고, 독립적인 모델·판정·읽기 전용 도구 단계의 중단은 11절의 재실행 규칙을 따른다. [중단 후 단계 판정](../../backend/app/workflows/agent_step.py) · [실행 재개](../../backend/app/workflows/runner.py)

### 6. No separate run time limit in the first version

Every place a run can wait already has a deadline (approval time limit, tool approval
expiry, the 7-day unknown check), and a running agent step follows the existing agent run
limits and cancellation.

### 7. Audit

`workflow.create`, `workflow.publish`, `workflow.archive`, `workflow.run_start`,
`workflow.run_finish` (outcome and reason), `workflow.run_cancel`, `workflow.step_unknown`;
decisions stay `approval.requested` / `approval.decided` / `approval.expired` on the
request. An unknown step is not the end of a run, so it is not `run_finish`.

### 8. AI editing proposes commands, the server builds the draft

`POST /api/workflows/{id}/assist` (W5, `app/workflows/ai_edit.py`) asks the system
`text_primary` model for one `WorkflowEdit` tool call: a question when the request is
ambiguous, or a short plan and edit commands (add, replace or remove a node, connect,
disconnect, set the inputs). The server applies the commands to the draft revision the
person sees, parses the result as a draft and runs the publish checks; a command that does
not apply, a reply that does not validate or a graph the checks reject goes back to the
model for up to two correction turns. Nothing is saved: accepting is an ordinary draft save, and publishing checks it
again. The model sees the draft, the person's runnable agents (id, name, description only)
and the turns of this screen, never agent prompts, tools, credentials or run data. The call
is booked to the person (`invoker_type="user"`).

편집기는 가장 최근 리비전에 자동 저장을 하나씩 보낸다. 충돌 시 서버 초안을 다시 받을 때까지 저장을 멈추고, AI 변경안은 생성 당시 리비전이 아직 저장된 상태에서만 사용자가 적용할 수 있다. 서버는 한 제안 안에서 노드 명령을 먼저 처리한 뒤 연결 명령을 적용해 뒤에 정의된 노드도 연결할 수 있게 한다. [편집과 충돌 처리](../../frontend/src/app/workflows/%5BworkflowId%5D/_components/workflow-editor-client.tsx) · [변경안 검증](../../backend/app/workflows/ai_edit.py)

### 9. Bounded loops: a back-edge from a decision (workflow-loop-plan)

The only cycle allowed is a back-edge from a `decision_bool`'s `true`/`false` exit to a step
that runs before it on every path (`checks.loop_shape`; any other cycle is still `cycle`). The
decision then needs `repeat.max_rounds` (1–10, the editor's default is 3) and a `limit` exit to
a step outside the loop. Loops may not overlap or nest, hold no approval, output or fail step,
and are left only through their decision. Reachability, branches, references and the editor
layout use the forward graph (the definition without back-edges).

Each time a loop runs a step again it is a new step row with the next `round` (unique per run,
node and round; earlier rounds are kept). Once the decision has run `max_rounds` times, or the
usage limit is reached before a new round, it takes `limit` instead, records the reason on the
step and audits `workflow.loop_limit` once. A reference with `previous: true` reads the last
round's value of a later step in the same loop (empty in round 1), so a rewrite sees the
review's feedback. Recovery, the unknown-step check and cancel are unchanged: they work from
the step rows, and an interrupted agent step follows the recovery rule in section 5.

참조와 루프 대상은 역방향 간선을 뺀 그래프에서 모든 경로가 거치는 노드로 판정한다. 이전 회차 참조를 쓰지 않는 정의에는 해당 키를 저장하지 않아 기존 정의가 같은 형식으로 남는다. 캔버스도 정방향 그래프를 따라 배치하고 되돌아가는 간선은 루프 옆에 그려 다음 단계가 어느 쪽인지 보이게 한다. [루프 참조 검증](../../frontend/src/features/workflows/lib/__tests__/loops.test.ts) · [캔버스 배치](../../frontend/src/features/workflows/components/workflow-canvas.tsx)

### 10. A published workflow as a chat tool (workflow-tool-plan)

An agent may carry published workflows as tools (`agent_workflows`, unpinned: a workflow step
never gets them). Only a root chat run builds them (`run_path="chat"`), from specs read when the
config is built, so preparation stays DB-free. A call finds or starts the run by its tool call
(`parent_conversation_id` + `parent_tool_call_id` are unique), then interrupts the chat with
`workflow_wait`; the resume value is never trusted, the tool re-reads the run. The leader's 5s
sweep (`chat_resume.resume_finished_chats`) resumes the chat through the same command path an
expired approval uses, once (`chat_resumed_at`). The chat card shows the run, decides its
business approval and cancels it. A workflow with a required file input cannot start from chat.

채팅 카드의 승인과 중단은 그 도구 호출이 만든 워크플로 실행에만 적용한다. 워크플로가 채팅의 대기 기록보다 먼저 끝나면 다음 점검에서 다시 확인해 채팅을 재개한다. 대기 기록이 커밋되기 전에 재개를 끝낸 것으로 표시하면 채팅이 영구히 기다릴 수 있다. [채팅 재개](../../backend/app/workflows/chat_resume.py) · [실행 카드](../../frontend/src/components/chat/tool-ui/workflow-tool-ui.tsx)

### 11. The remaining nodes (workflow-nodes-plan)

`switch` (case names are exits), `llm` and the `llm` decision (the system `text_primary` model,
answering a schema-checked `WorkflowOutput` tool, booked to the runner), `ask` (a business
request whose only decision is a written answer; expiry takes `timeout`), `notify` (one
in-app notice per step, `workflow.notify`), `tool` (read-only `web_search`, `web_scraper`,
`current_datetime`) and `file` inputs (the runner's unsent uploads; each referencing agent step
gets its own copy attached). Model and tool steps have no outside effect and run outside the
run's transaction, so a step cut off midway is simply run again; they do not start past the
usage limit. `for_each` and `parallel` keep one child row per agent execution
(`parent_step_id`, `branch_key`, `node_id = <node>.<key>`), each the envelope of its agent run
under section 5; children run in batches with nothing in flight between batches, an unknown
child is asked about on its own, and tools that need approval are refused inside a child
(no single resume point). Pins cover every agent a node runs (`agent_uses`: node id, or
`node.branch`). The run's chain is the rows without a parent.

파일 입력은 실행자의 업로드 ID로 확인하고 시작 시 사용 표시를 남겨 정리 작업이 단계 실행 전에 파일을 지우지 않게 한다. 해당 입력을 참조하는 에이전트 단계에만 파일을 첨부한다. 채팅의 모델 도구 호출에는 필수 파일 입력을 공급할 수 없다. 알림 단계는 알림과 단계 행을 함께 커밋해 복구 중 중복 발송을 방지한다. [실행 및 입력 보존](../../backend/app/workflows/runner.py) · [채팅 도구 입력](../../backend/app/workflows/chat_tool.py) · [병렬 단계 검증](../../backend/tests/test_workflow_nodes.py)

### 12. Schedules, webhooks, sharing and approvers (workflow-starts-sharing-plan)

`workflow_schedules` (interval, cron, once) fire from the leader's 30s sweep; a due row is
claimed by a compare-and-set on `next_run_at`, and three refused starts in a row pause it and
notify its maker. `workflow_webhooks` start runs with a secret token (only its hash is kept;
any mismatch is the same 404) and read the runs they started. Either way the maker is the
runner, `workflow_runs.started_from` and the audit say how it started, and file inputs are not
accepted. Sharing uses the OpenFGA `workflow` type with `consumer` (run) and `editor` (edit,
publish); legacy mode keeps owner-only, runs stay the runner's own, and agent steps load a
shared agent the way a chat run does. An approval node may name its decider: the runner
(default), the owner, or a person who can run the workflow (checked at publish and again when
the request is made; without access the runner decides and the request says why).

예약은 생성자가 정한 입력으로 발행본을 실행한다. 공유 워크플로를 다른 사용자가 승인해도 이후 단계는 원래 실행 주체로 이어가며, 승인한 사람은 별도로 기록한다. 웹훅 토큰은 발급 시에만 원문을 보여 주고 이후에는 해시로 확인한다. 예약이 마지막으로 시작한 실행은 ID로 가리키되 외래키는 실행에서 예약으로만 두어 순환 의존성을 피한다. [시작 방식](../../backend/app/workflows/starts.py) · [예약과 실행 관계](../../backend/app/models/workflow_start.py) · [공유 승인 검증](../../backend/tests/authz/test_workflow_sharing.py)

## Consequences

- Graph-wide parallel branches and merges, multi-step sub-flows per item and the
  judgment-model evaluator (plan item 22) still need more; the remaining needs are covered by
  the single-line runner (sections 9 and 11).
- The fingerprint is checked when a run starts. A setting changed while a run waits is used by
  the later steps of that run; only availability is checked per step. Pinning revisions
  (Q1 A) is the way out if that becomes a requirement.
- Sharing and approvers (section 12) replace the owner-only first version; a workflow has no
  ownership transfer (the type has no `can_govern`).
- The E2E stack starts a job worker next to the backend (`buildJobWorkerCommand` in
  `frontend/scripts/e2e-lane-runtime.mjs`), so every scripted run exercises the real topology.
