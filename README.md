<div align="center">

<img src="docs/images/moldy-mascot.webp" alt="Moldy mascot" width="132">

# Moldy

**Moldy is an open-source, self-hosted, no-code AI agent builder.**

[몰디 한국어 README](README_KO.md) · [Watch two demos](#product-demos) · [Quick start](#quick-start) · [Features](#features) · [Docs](#documentation)

</div>

## What is Moldy?

Describe a task in chat to build an agent, connect agents in a visual workflow
editor, or work alongside them in a project room. Under the hood, LangChain’s Deep Agents SDK
runs the agents and LangGraph saves their conversation checkpoints.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/product/en/chat.webp"><img src="docs/images/product/en/chat.webp" width="100%" alt="Agent chat showing a team wiki improvement brief"></a><br>
      <strong>Agent chat</strong></td>
    <td width="50%" valign="top">
      <a href="docs/images/product/en/builder.webp"><img src="docs/images/product/en/builder.webp" width="100%" alt="Conversational builder with a request to create a weekly research agent"></a><br>
      <strong>Build by chat</strong></td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/product/en/workflow.webp"><img src="docs/images/product/en/workflow.webp" width="100%" alt="Workflow editor linking an input, research step, and summary output"></a><br>
      <strong>Workflow editor</strong></td>
    <td width="50%" valign="top">
      <a href="docs/images/product/en/office.webp"><img src="docs/images/product/en/office.webp" width="100%" alt="Optional 3D view of the Research Lab project room with six agents at their desks"></a><br>
      <strong>Moldy Office · 3D project room view</strong> · <a href="#moldy-office">See an approval</a></td>
  </tr>
</table>

### Product demos

Recorded in Moldy with a scripted demo model. Moldy handles the file writes and approvals.

<details>
<summary>Build a wiki editor by chat and share its brief with the team · 47s</summary>

Choose a name and answer style in the conversational builder, then review its suggested tool and instructions. Ask the new agent to map the onboarding path. It replies with a Mermaid diagram and a checklist. In the same chat, ask for a Markdown brief and share the finished file in a project room.

The recording uses the English interface and captions. Some builder prompts appear in Korean.

<img src="docs/media/en/agent-demo.webp" width="720" alt="Choosing a name and approving tools in the conversational builder, reading a Mermaid diagram and table in chat, then opening the generated brief in the project room">

[Watch in full resolution (MP4)](docs/media/en/agent-demo.mp4)

</details>

<details>
<summary>Assign and approve work in Moldy Office · 27s</summary>

Ask Pip for the local time and approve the lookup. Then open the wiki brief the team shared on the room shelf.

<img src="docs/media/en/office-demo.webp" width="720" alt="Entering a project room in 3D, assigning work to Pip, approving the raised hand, and opening a shared file on the shelf">

[Watch in full resolution (MP4)](docs/media/en/office-demo.mp4)

</details>

<details>
<summary>Sign-in and agent settings</summary>

**Sign in to Moldy**

![English Moldy sign-in screen](docs/images/product/en/login.webp)

**Configure an agent**

![English agent settings with model and instructions](docs/images/product/en/settings.webp)

</details>

## Quick start

With Docker and Compose installed, run:

```bash
git clone https://github.com/YooSuhwa/natural-mold.git
cd natural-mold
docker compose up -d --build
```

1. [Create the first operator from the Docker terminal](docs/docker-quickstart.md#4-첫-로그인),
   then [sign in](http://localhost:3000/login).
2. Open [Settings → Credentials](http://localhost:3000/settings/credentials) and
   add a personal LLM credential. For an OpenAI-compatible endpoint, enter its
   full base URL, including the version segment, for example `https://your-host/v1`.
   You can skip this step if your company has assigned your organization a shared key for the provider.
3. [Create an agent manually](http://localhost:3000/agents/new/manual). Give it a name,
   choose a model from the provider your key is for, and save. If the model is missing,
   an operator can add it in [Settings → Models](http://localhost:3000/settings/models).
4. Open the agent’s chat and ask, “Give me a three-step checklist for reviewing a document.”

To use the conversational builder, ask an operator to configure the builder's
model in [System LLM](http://localhost:3000/settings/system-llm) using a key from
[System Credentials](http://localhost:3000/settings/system-credentials). System
models also serve the assistant and image generation. Agent chat uses personal
or company shared credentials.

See the [Docker Compose installation guide](docs/docker-quickstart.md) for what the stack
contains, how to change host ports (for example `MOLDY_POSTGRES_PORT`) and how
to start over (`docker compose down -v` deletes the volumes).

For automatic [document engine selection](scripts/document-engines/README.md), run
`python3 scripts/document-engines/deploy.py auto up -d --build`. A verified bundle enables
editing, conversions and OCR. Missing or invalid bundles retain the built-in previews.

Signup verification and password reset use Resend. An operator sets the sending
key and From address in **Settings → System Credentials → Account email**, then
confirms a test email to activate the configuration. Moldy encrypts the saved key.
See the [operator guide](docs/operator-setup.md)
for the required environment variables, HTTPS setup, and staged rollout. See the
[authorization guide](docs/org-authz-operations.md) for production access controls.

## Features

### Chat

We asked the wiki editor how to improve onboarding docs for new teammates. After approving the file write, we opened `wiki-brief.md` beside the chat to see what to change first and how to check each change.

<a href="docs/images/product/en/wiki-brief.webp"><img src="docs/images/product/en/wiki-brief.webp" width="360" alt="Team wiki brief with a table of priorities, actions and checks"></a>

- **Streaming runs.** Ordinary and side chats use AG-UI 1.0 with assistant-ui.
  The browser can reopen a running conversation and recover its saved messages,
  tool results and pending approvals without starting another run. Messages
  typed during a run can be queued.
- **Goals and background work.** With the relevant settings enabled, set a
  goal with completion criteria, send instructions to a running agent or a
  specific subagent, and hand off a task that can finish after the parent reply.
  Completion notifications reopen the result and can link to a specific file version.
- **Branching.** Editing a user message or regenerating a reply forks the
  LangGraph checkpoint; `<N/M>` arrows switch between sibling branches.
- **Human-in-the-loop.** Approval cards for risky tool calls let you approve,
  reject or edit the arguments, limited to the decisions each tool allows.
  Several pending calls can be approved at once. Agents can also ask you
  questions (`ask_user`).
- **Generative UI.** Tool results can render as tables, charts, stat tiles or
  terminal output instead of raw JSON.
- **Attachments.** Uploaded files appear in messages and in the conversation
  file list. Text files provide model context. Organizations can configure a
  separate vision model to describe image attachments for text-only chat models.
- **Find, export and retry.** Ctrl/Cmd+F searches the conversation,
  conversations export to Markdown or JSON, and a failed run shows the error
  with a retry button.
- **Long conversations.** Context compaction leaves a summary marker, and the
  composer shows a context-window gauge. Pinned conversation summaries and an
  outline in the right rail help with navigation.
- **Subagents.** Delegated subagents appear as named cards and a team strip.
- **Side chat.** Select text in a reply to open a separate side conversation
  that quotes it.
- **Conversation references and requests.** When enabled, an agent can look up
  your past conversations with it or send a request to another of your
  conversations and receive a reply. You opt in to receiving requests.
- **Share links and traces.** A read-only `/shared/<id>` page for a
  conversation, a per-conversation trace view, per-message token usage with
  TTFT and tokens per second, and optional LangSmith and Langfuse export.
  `TRACE_OTLP_ENDPOINT` sends the same spans to one more service that reads
  OpenTelemetry GenAI traces, such as MLflow or Phoenix. The text of a chat is
  sent to none of them.
- **MCP Apps.** UI resources provided by MCP servers render inside the chat.

### Building agents

- **Conversational agent builder.** Describe the job you want the agent to do.
  The builder asks follow-up questions and suggests options. You can also use a manual form or a template.
- **Agent runtime.** Moldy runs agents with LangChain’s Deep Agents SDK (`deepagents`).
  LangGraph saves conversation checkpoints in PostgreSQL so you can revisit a branch.
- **Runtime policy.** An agent's runtime policy is versioned. Each conversation
  keeps an immutable snapshot of the policy it started with
  ([ADR-022](docs/design-docs/adr-022-runtime-policy-lifecycle.md)).
- **Models.** Model discovery through a credential, model tests and health
  status, and a fallback list per agent. Operators choose the system models for
  the builder, assistant and image generation (`text_primary`,
  `text_fallback`, `image`).
- **Assistant panel.** An in-app assistant that helps edit an agent's
  configuration.

### Workflow automation

Published Moldy workflows can run on a schedule, from a webhook, or as a tool an agent calls in chat.

- Use the visual workflow editor to connect agent and model steps with conditions, bounded loops, parallel work,
  human approvals, questions, and notifications.
- Check a draft, publish a version, then test it and inspect execution history and step results.
  The AI editor proposes changes for you to review before applying them.
  See the [workflow execution model](docs/design-docs/adr-026-workflow-execution.md) for details.

### Project rooms

Each project room is a shared workspace for multi-agent collaboration. In **Projects** (`/projects`), assign
work, follow agent handoffs and approvals, and publish specific versions of results
to the room's file list. Use **Always-on** to send work into a room on a schedule
or through a webhook, with a fixed agent and authorized connections.

Project rooms and Moldy Office are on by default for personal and new company
workspaces. Existing companies keep their previous defaults and administrator choices.
See the [upgrade guide](docs/operator-setup.md#91-기존-설치-업그레이드).

#### Moldy Office

Moldy Office is an optional project room view that visualizes agent activity in a
3D virtual office. Send a task and watch the
courier bird carry an envelope to the assigned agent. When an agent raises a
hand for approval, you can respond on the spot. Open the whiteboard to follow
a collaboration or the bookshelf to read the version of a file the team produced.

<a href="docs/media/en/office-demo.mp4"><img src="docs/images/product/en/office-approval.webp" width="760" alt="Room overview and the approval request from Pip"></a>

[Watch the Office demo (MP4)](docs/media/en/office-demo.mp4)

Your existing agents appear as soon as you enter. Select one to see its work
or customize its appearance. Between tasks, agents can play table tennis, get
coffee or take a break. The Office menu also has Christmas and Halloween skins.

[Start Moldy Office](#start-moldy-office)

### Tools, skills and MCP

- **Built-in tools:** web search, web scraper, current date and time, Tavily,
  Naver and Google search, Gmail, Google Calendar, Google Chat webhook, HTTP
  request.
- **Model Context Protocol (MCP).** Connect agents to tools from MCP servers over
  stdio, SSE or Streamable HTTP. Moldy provides registry presets, a tool probe before saving, and MCP OAuth.
- **Skills.** A skill is a `SKILL.md` plus files. Skills can be written in an
  editor, uploaded as `.skill` packages, or built by chatting in the skill
  builder (`/skills/builder`). Each skill has a studio with source, versions and
  rollback, evaluation (including a with/without-skill comparison and cost) and
  user feedback. Skill scripts run through `execute_in_skill`, which asks for
  approval by default and, with `SKILL_SANDBOX_ENABLED` (on in the Docker
  stack), runs each call in an isolated sandbox.
- **Approval and registration policies.** Companies can restrict approval modes
  for tools, MCP, skills, and subagents, and set registration review and sharing
  rules. When policy permits, a user can grant and revoke tool access for a single
  conversation. See the [tool governance guide](docs/exec-plans/active/tool-governance-plan.md).

### Marketplace, artifacts, memory, API and schedules

- **Marketplace.** Publish skills, MCP server templates and agent specs; install
  them as independent copies, bind credentials at install time; operators
  moderate submissions.
- **Bundled skills.** Install Image Generation, Deep Research with source
  citations, or a document skill for DOCX, XLSX, PPTX, or Korean patent HWPX from
  the marketplace. Deep Research requires approved search providers and a positive
  monthly search limit for the organization. Attach the `research_search` tool
  to the agent as well. Skill installation matches declarations to catalog entries.
  Agents still need permission to use each tool.
- **Artifacts.** Files the agent writes are listed in `/artifacts` and previewed
  in the chat's right rail.
- **Memory.** User and agent memory with settings, proposals that need approval,
  and a recall chip in chat. Agents also have a shared memo.
- **Agent API.** Deploy an agent behind API keys and call it from other systems
  ([docs/agent-api.md](docs/agent-api.md)).
- **Schedules.** Cron and interval triggers with run limits, end dates,
  auto-pause after repeated failures, and run history.

### Organizations and permissions

The organization and authorization layer
([ADR-023](docs/design-docs/adr-023-org-authz.md)) is merged, but its stricter
behaviour is off by default (`AUTHZ_MODE=legacy`, `DB_RLS_ENABLED=false`).
Existing installs are moved into a default company and default organization on
upgrade.

- **Companies and organizations.** A company (tenant) contains organizations,
  members, groups and roles. Users switch organizations from the sidebar.
  `DEPLOYMENT_MODE` selects a single company (`single_tenant`) or SaaS
  (`multi_tenant`).
- **Invitations and sign-up policy.** Organization and company invitations
  (`/invite/<token>`); `REGISTRATION_POLICY` is `default_org`, `personal_tenant`,
  `invite_only` or `closed`. `personal_tenant` (`multi_tenant` only) gives every
  uninvited sign-up its own company and organization, which that person
  administers, so strangers are separated by the company boundary.
- **Sharing.** Agents, skills, tools, MCP servers and credentials can be shared
  with users, groups or organizations. Each resource has an access list and
  ownership transfer.
- **OpenFGA.** Permissions are modelled in
  [`backend/app/authz/model.fga`](backend/app/authz/model.fga). The rollout goes
  `legacy` → `shadow` (OpenFGA decisions are only recorded and compared) →
  `enforce`, one resource type at a time with `AUTHZ_ENFORCE_TYPES`. Operators
  watch sync status at `/settings/admin/authz`.
- **Readiness and connections.** Before a run, Moldy checks that the agent's
  credentials and connections are usable and shows what is missing.
  Credentials can be shared or per user; when a tool needs your own login, the
  chat shows an `auth_required` card to connect it.
- **Access requests and notifications.** Users can request access to a
  resource; admins review requests at `/settings/organization/requests`. A
  notification bell sits in the sidebar.
- **Audit and usage limits.** Audit events, usage reports, and spend limits per
  company, organization, user and agent (warnings at 80%, blocked at 100%).
- **Member budgets.** The chat composer and **Settings → Usage** show weekly and
  monthly balances, the amount available under the current organization's limits,
  and reset times. Administrators can set weekly and monthly limits for
  members by default. Company, organization and agent totals are monthly.
- **Company SSO.** OIDC and LDAP/Active Directory, DNS domain verification,
  just-in-time provisioning and group-to-role mapping.
- **Data isolation.** Optional company-scoped PostgreSQL row-level security,
  per-company data keys, company export, scheduled deletion and purge, and a
  production startup check that refuses plaintext internal connections unless
  allowed.
- **Admin screens.** Company (`/settings/company`: members, models, policies,
  SSO), organization (`/settings/organization`: members, groups, roles,
  catalog, requests) and platform (`/settings/admin/tenants`, `multi_tenant`
  only).
- **Guardrails.** Companies can configure run guardrails under **Settings →
  Company → Guardrails** and choose which defaults and locked rules agents inherit.
  Separate text protection can redact or block messages before storage and protect
  responses in web chat and project rooms. Each path needs its [deployment switch](#configuration)
  and a company policy.

### Credentials

- **Cipher V2.** Credential payloads are encrypted with HKDF-SHA256 and
  AES-256-GCM, with multiple keys and scheduled rotation to the active key.
- **System and user credentials.** Operators manage system credentials; users
  manage their own at `/credentials`. Vault or environment references are
  supported for external secrets.
- **Company shared keys.** Keys a company admin registers and designates to an
  organization serve that organization's agent chat (when the member has no
  own key, or as the model default) and tools and MCP servers in shared-account
  mode. Platform (operator) keys never serve agent chat (ADR-016 §9).
- **Korean services.** Definitions for SRT, KTX, Forest Trip, KIPRIS, DART,
  ODsay, Coupang Partners and the K-Skill proxy.

## Architecture

| Layer | Technology |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TailwindCSS v4, shadcn/ui, assistant-ui, TanStack Query, Jotai, next-intl |
| Backend | FastAPI, SQLAlchemy 2.0 async, Alembic, APScheduler, Python 3.12 |
| Agent runtime | LangChain 1.x, LangGraph 1.3.6, `deepagents` 0.7.58 (`create_deep_agent`), LangGraph `AsyncPostgresSaver` |
| Data | PostgreSQL 16, Alembic head `i100_agent_office_appearance` |
| Authorization | Owner checks (legacy) or OpenFGA (shadow / enforce), optional PostgreSQL row-level security |
| License | MIT |

```mermaid
flowchart LR
  UI["Frontend<br/>Next.js 16 + assistant-ui"] -- "REST + SSE" --> API["Backend<br/>FastAPI routers → services"]
  API --> RT["agent_runtime<br/>deepagents create_deep_agent"]
  API --> AZ["authz<br/>legacy / shadow / enforce"]
  AZ --> FGA[("OpenFGA")]
  API --> PG[("PostgreSQL 16<br/>app data + checkpoints")]
  RT --> PG
  RT --> EXT["LLM providers · MCP servers · tools"]
  SCH["APScheduler<br/>triggers, sync, retention"] --> API
```

- Backend layers: `routers/` (HTTP and permission policy) → `services/`
  (business logic) → `models/` (SQLAlchemy).
- `agent_runtime/` assembles models, tools, skills, memory, subagents and
  middleware and runs them with `create_deep_agent`. The chat service projects
  the saved LangGraph run events as AG-UI over SSE.
- Authorization data lives in PostgreSQL; OpenFGA holds a derived copy kept in
  sync through an outbox.
- Frontend: `lib/api/` → TanStack Query hooks → components; client state in
  Jotai.

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Deployment and operations

### Start Moldy Office

The standard stack includes the Office gateway on port 3000. To also expose port 8080, add the `docker-compose.office.yml` overlay.

```bash
docker compose up -d --build
```

1. On a fresh installation, [create the first operator in the Docker terminal](docs/docker-quickstart.md#4-첫-로그인). Sign in at [Moldy](http://localhost:3000) and follow the model setup in [Quick start](#quick-start).
2. For an upgraded company, check **Project rooms** and **Moldy Office** under company and organization feature settings.
3. Open [Projects](http://localhost:3000/projects) and select a room you can view. If you are starting with an empty workspace, choose **Create room** and add an agent.
4. Select **View in 3D** in the room header. You can also open [Office home](http://localhost:3000/office/) directly. It opens your only active room or lets you choose when you have several.

To explore the scene first, open the [six-agent demo](http://localhost:3000/office/studio).

To run just the demo locally, use Node.js 26.15.1 and Bun 1.4.5 from the repository root:

```bash
bun install --frozen-lockfile
bun run --cwd office dev
```

Open `/office/studio` on the local address printed by Vite. See the [Office guide](office/README.md) to connect the dev server to your Moldy web app and API.

### Skill inspection and evaluation

Personal and company installations require inspection by default. For local development, run Docker and use `bash docker/skill-inspector/install.sh /path/to/wheels` with a cached `python:3.12-slim` image and the [pinned Linux ARM64 wheels](docker/skill-inspector/SHA256SUMS). Restart the API and job worker, then retry inspection in Skills. Both processes must see the same files and image ID. This setup uses a host worker with Docker CLI access. The standard Compose worker has no Docker access. Missing dependencies block inspection.

For packages with dependency manifests, prepare offline OSV archives in `PyPI/all.zip` and `npm/all.zip` under the source directory. From `backend/`, run `uv run --no-sync python -m app.skills.intake.osv "$SOURCE" "$DEST" "$COLLECTED_AT" "$PYPI_SHA256" "$NPM_SHA256"` with a timezone-aware ISO 8601 timestamp less than seven days old and verified hashes. Set `SKILL_OSV_ROOT` to the absolute path of `$DEST/current` and restart the API and worker.

To fetch the public PyPI and npm archives directly, run `uv run --no-sync python -m scripts.refresh_skill_osv --download "$DEST"` in `backend/` on a host with the pinned inspector image. The command checks transport checksums and archive structure, then runs two offline samples before switching `$DEST/current`. A failure leaves the current snapshot in place. Refresh before seven days have elapsed since the older upstream modification time. Previous bundles remain available for recovery. The command does not schedule updates.

Private chat imports and the evaluation worker default to enabled. Use `SKILL_INTAKE_CHAT_ENABLED=false` or `SKILL_EVALUATION_ENABLED=false` to disable them. Paid evaluations require a priced model, cost approval and separate consent for external transfer. Installation grants no command execution privileges.

To upgrade an existing installation, stop accepting new paid evaluations, let the running ones finish, and then upgrade. If a paid evaluation is still unfinished, the migration stops without changing any data. The [upgrade guide](docs/operator-setup.md#91-기존-설치-업그레이드) lists the commands.

For paid evaluations through LiteLLM, set `SKILL_EVALUATION_LITELLM_ORIGIN` to a trusted HTTPS origin and use its `/v1` endpoint for the OpenAI-compatible system model. Set `SKILL_EVALUATION_LITELLM_CALL_MAX_USD` to the gateway’s guaranteed per-call ceiling including fees. For agent execution, you can set a separate `SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD`. If omitted, execution uses the same ceiling as grading. Each ceiling must cover the maximum token cost for that role. The gateway must return a unique `x-litellm-call-id` per request, `x-litellm-response-cost` in USD and input/output token counts. Missing evidence leaves the charge pending without automatic retry. A reported overage is recorded and stops subsequent calls.

Use the actual limits guaranteed by your gateway. The following values are examples.

```dotenv
SKILL_EVALUATION_LITELLM_ORIGIN=https://gateway.example.com
SKILL_EVALUATION_LITELLM_CALL_MAX_USD=0.00330000
SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD=0.00900000
```

### Skill sandbox

On personal local Docker installations, eligible offline skills reuse their own
workspace within a conversation by default. This includes uploaded packages.
Moldy checks the installed files and current permissions on each call. Skills
that need network access or credentials run in a fresh container for each call.
Personal use requires no billing report or organization grant. See
[eligibility and exceptions](docs/design-docs/skill-sandbox-docker.md#7-대화별-작업환경-재사용).
The script runs as an unprivileged user, sees
only that skill's files and the conversation's output files, gets credentials
for that one command, and has no network unless the skill declares
`requires_network` (internal addresses stay blocked even then).

```bash
docker compose ps opensandbox                       # sandbox server: healthy
docker compose logs opensandbox                     # server log
docker ps --filter name=sandbox-                    # active and retained sandboxes
GOAL_SANDBOX_ENABLED=false docker compose up -d backend run-worker  # stop reuse only
SKILL_SANDBOX_ENABLED=false docker compose up -d    # stop skill commands that require sandbox isolation
```

The first start downloads the OpenSandbox images (about 730 MB). The
`opensandbox` service starts containers through the Docker socket, so it can
control the Docker host. Local development (`uv run uvicorn`) keeps the sandbox
off by default; to use it there, see
[docs/design-docs/skill-sandbox-docker.md](docs/design-docs/skill-sandbox-docker.md)
section 5.

### Guardrail Korean model

**Does Docker enable chat protection on startup?** Rooms redact personal data and prohibit original retention by default in companies without a saved policy or publication record. On first startup, `pii-model-fetch`
downloads the pinned schift-ko-pii-v7 files (about 160 MB) and checks their hashes.
A healthy `pii-detector` means the model has loaded.

Admins can publish a policy for web chat. Protection restricts mid-run instructions, queue editing
and certain tool views. Public links with protection hide files and traces. Company administrators can select
**Off**, **Observe** or **Enforce** under **Settings → Company → Guardrails**.
Explicit installation opt-outs and unpublished drafts are preserved. Observe records
detections. Enforce applies the configured actions. Mandatory company rules take precedence
in both modes. A policy can use local ko-pii rules or require the Korean model. If the required
model is unavailable, affected requests are held. See the [Docker chat protection setup](docs/docker-quickstart.md#웹-채팅과-프로젝트-룸의-텍스트-보호).

```bash
docker compose logs pii-model-fetch          # downloaded / reusing / download failed
docker compose ps pii-detector               # healthy once the model is loaded
GUARDRAIL_PII_MODEL_URL= docker compose up -d   # clear the default connection URL (detector still starts)
```

Operators can enable or disable the model connection, change its address and test the
connection under **Settings → Guardrail model** (`/settings/guardrail-model`). A
saved value overrides the environment until it is reset.

On a network that inspects TLS, set `MOLDY_BUILD_EXTRA_CA` in the root `.env` to
the company CA file so the image build can reach the PyTorch CPU index. Copying
a downloaded model in by hand is described in
[docs/docker-quickstart.md](docs/docker-quickstart.md).

### Install profiles and system status

`INSTALL_PROFILE` in the root `.env` (`minimal` by default; also `external_api`,
`gpu`, `kubernetes`, `airgapped`) says which components this installation is
expected to run. It switches nothing on or off. Operators see every component
(database, pgvector, job worker, file storage, MCP runtime, Korean model, skill
sandbox) checked against it under **Settings → System status**
(`/settings/system-status`). The stack also runs the job `worker` and the shared
`mcp-runtime`. File storage stays on the local volume unless you choose S3:

```bash
STORAGE_BACKEND=s3 docker compose --profile s3 up -d   # with the bundled SeaweedFS
```

[docs/docker-quickstart.md](docs/docker-quickstart.md) lists what each profile
requires.

### MCP gateway and tool review

Both `bun run dev` and Docker default to `MCP_GATEWAY_ENABLED=true`. With no runtime URL,
the local launcher starts a loopback relay and shares its temporary token secret only
with the API and workers. When enabled, the backend never connects to an
external MCP server itself. Agent tool calls, MCP Apps, discovery, connection tests,
health checks and OAuth metadata all go through the `mcp-runtime` relay. The relay lets a
run call only the tools it selected and holds the server's credentials sealed in
short-lived tokens. Newly discovered tools wait for a server manager's approval on the
server detail before agents can use them. A changed definition pauses calls until review.
The relay connects only to public addresses. An MCP server at a private address, such as one
on the company network, needs its host in the operator's `OUTBOUND_PRIVATE_ALLOWED_HOSTS`.
When that is empty under `APP_ENV=dev`, `localhost`, `127.0.0.1` and `host.docker.internal` are
allowed. A server that is not allowed stays registered, and its connection test says why it was
not reached. An explicit `MCP_GATEWAY_ENABLED=false` keeps the existing direct connection path.

`MCP_READ_ONLY_TRUSTED_ORIGINS` is an empty list by default. To let MCP tool
annotations and name or description hints affect read-only classification, an
operator must explicitly trust the server's origin.

### Approval inbox, unattended runs and emergency stop

The approval inbox (`/approvals`) collects requests from runs that pause for a
decision. In chat, the first decision from the approval card or inbox takes
effect. Requests expire after 24 hours by default (`APPROVAL_TTL_MINUTES`).

- **Agent schedules.** New schedules wait in the inbox by default. A schedule
  set to `blocked` skips the call and lets the run continue. Agent schedules run
  at least 15 minutes apart, with up to 20 per user. A new schedule pauses after
  10 consecutive failures by default.
- **Agent API.** Deployments default to `blocked`. An `inbox` deployment can pause
  a native `runs/wait` request for the owner's approval and let the caller poll
  for the result. Streaming and OpenAI- or Dify-compatible endpoints return a
  blocked tool result. See [Agent API approval behavior](docs/agent-api.md#tools-that-need-approval).
- **Emergency stop.** Stop an agent, a user's agents, or an MCP server to block
  new runs and calls, cancel affected work and approvals, pause schedules, and
  disable API deployments. Releasing the stop requires a reason.

## Local development

Requirements: [uv](https://docs.astral.sh/uv/) (installs Python 3.12),
Node.js 26.15.1 (`.node-version`) with [Bun 1.4.5](https://bun.com/), and Docker for
PostgreSQL.

### Run the stack over local HTTPS (macOS and Linux)

Complete the database and backend setup below through the migration step once in
the main checkout. In a linked worktree, run `bash scripts/worktree-setup.sh` to
share that environment and data. From the root of the checkout you want to run, use

```bash
bun install --frozen-lockfile
bun run dev
```

[Portless](https://portless.sh/https) may ask for administrator privileges to trust
its local CA on first use. Open the URL printed beside `Moldy ready`. The main checkout
uses `https://moldy.localhost`. Linked worktrees add a prefix from the last branch
segment or a hash of the checkout path for a detached HEAD. To resolve a name
collision, use `PORTLESS_PREFIX=chat bun run dev`.

The Office Vite server serves `/office/` and `/office/studio` and proxies web and API
requests to Next.js and FastAPI. Both workers start with the servers. Each checkout
gets its own ports and host-only cookies. Worktrees using the same database share
data and job queues. The launcher respects `PROJECTS_ROOMS_OFFICE_ENABLED=false`.

From any terminal in the same checkout, run `bun run dev:status` to see its URL
and state. You don't need to repeat a custom prefix. The command returns zero for
`ready` after checking `/api/health` and `/login` over HTTPS, and one for `starting`,
`unhealthy`, `stopping`, or `stopped`. If the API stops responding during a reload, the launcher
allows 30 seconds for recovery before shutting down that checkout's stack.

Use `bun run dev:stop` or Ctrl+C in the original terminal to stop this checkout's
servers and workers and remove its route. Once all users of the shared proxy have
finished, `bun run portless proxy stop` stops the proxy too.

### Run individual services over HTTP

```bash
# Database
docker compose up -d postgres

# Backend (http://localhost:8001/docs)
cd backend
cp -n .env.example .env         # set ENCRYPTION_KEYS and JWT_SECRET on first setup
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --reload-dir app --port 8001

# Run worker, in another terminal from the repository root
cd backend
uv run python -m app.jobs.worker --types conversation.run,conversation.run@v2,conversation.run@v3,conversation.run@v4,conversation.run@v5,conversation.room.run@v1,conversation.room.run@v2,conversation.room.run@v3,conversation.room.run@v4,conversation.room.run@v5,conversation.room.run@v6,conversation.room.run@v7,trigger.run,agent_api.run

# General worker for workflows and other background jobs, in another terminal
cd backend
uv run python -m app.jobs.worker

# Frontend (http://localhost:3000), in another terminal
cd frontend
cp .env.example .env.local      # NEXT_PUBLIC_API_BASE_URL=http://localhost:8001
bun install
bun run dev
```

`backend/.env.example` turns on `E2E_SEED_USER_ENABLED`, which creates a local
Playwright `super_user` at startup (skipped when `APP_ENV=production`). Because
that account exists before you register, you will not be the first user: sign
in with the E2E account, or disable the seed before the first start.

**Worktrees.** In a git worktree, run `bash scripts/worktree-setup.sh` once. It
links `backend/.env` to the main checkout so all worktrees share the same
database, `ENCRYPTION_KEYS` and `JWT_SECRET`, and makes Git use the hooks in that
worktree's own `.husky`. When running several backends,
keep the frontend port, backend port, `CORS_ALLOWED_ORIGINS` and
`NEXT_PUBLIC_API_BASE_URL` matched, and fix the port with
`bun run dev -- --port <port>`. A PostgreSQL advisory lock elects one scheduler
leader per shared database. Another backend takes over if the leader loses its
connection, and the leader reconciles changes made through other backends.

### Chat transport and rollback

Browser chats use AG-UI. Apply backend migrations through
`i100_agent_office_appearance` when upgrading an existing installation. Test
rollback with the previous compatible server and frontend image pair on a copy
of the database at the current schema before rolling back a deployment.

## Configuration

See the [environment file](backend/.env.example) for the full configuration.

Personal workspaces and new companies start with project rooms, 3D Office, mid-run instructions, goals with completion criteria, work notifications and background subagents enabled. Existing companies keep their previous settings.

When you upgrade an installation that copied an older `.env.example`, check `backend/.env` for an empty `GUARDRAIL_DEFAULT_TEMPLATE=`. It turns off the default secret blocking and card number redaction until a company saves its own policy. Delete the line or set it to `kr-minimum`, then restart.

<details>
<summary>Show key environment variables and defaults</summary>

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL`, `DATABASE_URL_SYNC` | local `moldy` DB | Async URL for the app, sync URL for the LangGraph checkpointer. Set both when you change the database. |
| `ENCRYPTION_KEYS` | none | Comma-separated 64-character hex keys; the first one is active. `python -c "import secrets; print(secrets.token_hex(32))"` |
| `JWT_SECRET` | none | Signs access tokens. |
| `APP_ENV` | `dev` | `production` enables startup safety checks and skips dev seeding. |
| `ALLOW_FIRST_USER_AS_ADMIN` | `true` | Applies only to legacy signup in development with `ACCOUNT_MAIL_SIGNUP_ENABLED=false`. Set to `false` in production. |
| `ACCOUNT_PUBLIC_ORIGIN` | empty | Public HTTPS origin used for password reset links, for example `https://moldyai.com`. |
| `ACCOUNT_MAIL_TEST_RECIPIENT` | empty | Fixed inbox for confirming a candidate account mail configuration. |
| `ACCOUNT_MAIL_ISSUANCE_PAUSED` | `false` | Stops issuing account emails when set to `true`. Previously issued valid codes and links can still be confirmed. |
| `NEXT_PUBLIC_MOLDY_LOGIN_3D` | `true` | Show the 3D sign-in mascot. Set to `false` at build time to use the fallback. Reduced motion and devices without WebGL2 use the fallback automatically. |
| `WEEKLY_LIMIT_WRITES_ENABLED` | `true` | Set to `false` on all instances during mixed-version upgrades. Existing weekly limits remain enforced and administrators can clear them. |
| `CONVERSATION_GATE_WEB_ENABLED`, `CONVERSATION_GATE_ROOM_TEXT_ENABLED` | `true` | Install text processing for web chat and Rooms, respectively. Unconfigured companies redact Room text by default. Disabling Rooms text also pauses posts and edits. |
| `CONVERSATION_GATE_WEB_DEFAULT_ENABLED` | `false` | Automatically apply installed web protection to companies without saved settings or a publication record. |
| `CONVERSATION_GATE_NEW_COMPANY_MODE` | `observe` | Initial input inspection mode for new companies and personal workspaces. Also accepts `off` and `enforce`. Saved settings stay in effect. |
| `MCP_READ_ONLY_TRUSTED_ORIGINS` | `[]` | JSON list of MCP origins trusted to provide read-only annotations or hints. |
| `REGISTRATION_POLICY` | `default_org` | `default_org`, `personal_tenant` (`multi_tenant` only), `invite_only` or `closed`. |
| `DEPLOYMENT_MODE` | `single_tenant` | `multi_tenant` enables platform company management. |
| `ORG_MULTI_ENABLED` | `true` | `false` limits each company to one organization and hides organization creation. |
| `AUTHZ_MODE` | `legacy` | `legacy`, `shadow` or `enforce`. |
| `AUTHZ_ENFORCE_TYPES` | empty | Types enforced in `enforce` mode. Empty means all types. |
| `OPENFGA_API_URL`, `OPENFGA_API_TOKEN`, `OPENFGA_STORE_ID`, `OPENFGA_MODEL_ID` | `http://openfga:8080`, empty | Needed from `shadow` on. Store and model IDs come from `python -m app.authz.cli bootstrap`. |
| `DB_RLS_ENABLED` | `false` | Company-scoped row-level security; turn on only after the database role split in the operator guide. |
| `TENANT_DATA_KEYS_ENABLED` | `false` | Per-company data keys (ciphertext v2) for credentials and SSO secrets. |
| `RETENTION_SWEEP_ENABLED` | `false` | Daily job that deletes data past each company's and organization's retention policy. Nothing is deleted while it is off. |
| `TENANT_PURGE_ENABLED` | `false` | Daily job that permanently deletes companies whose deletion grace period has ended. Scheduling and cancelling a deletion work either way. |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:3000,...` | Must include every frontend origin. |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8001` | Frontend; inlined into the bundle at build time. |
| `LANGSMITH_TRACING` | `false` | `true` records agent runs in LangSmith: what ran, how long it took, token counts and tool names. The text of a chat is never sent. |
| `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT` | empty, `moldy`, empty | LangSmith key and project. Set `LANGSMITH_ENDPOINT` for a region other than the US or for your own installation. |
| `LANGSMITH_CAPTURE_INPUT_OUTPUT` | `false` | `true` also sends the input and output of scheduled, Agent API and workflow runs. The text of a chat is not sent even then, and neither is a run of an agent that guardrail rules apply to, which includes the default template `kr-minimum`. Ignored when `DEPLOYMENT_MODE=multi_tenant`. |
| `CHAT_RUN_RECOVERY_ENABLED` | `true` | Another API can take over an eligible chat after its owner stops sending heartbeats. Set `false` to stop enrolling chats and close abandoned ones on the general sweep. |
| `CHAT_RUN_EXECUTION` | `worker` | New chat, trigger and Agent API runs use a matching run worker when available. If none is available or the setting is `api`, the accepting process runs them directly. Background tasks started by a parent agent always need a compatible run worker to start or resume. |
| `CONVERSATION_GOALS_ENABLED` | `true` | Operator emergency stop for goals with completion criteria. Who may use them is the `chat.goals` feature setting (company, then organization). How far a goal goes alone is set there too: `chat.goals.max_followups` (default 3), `chat.goals.max_no_progress` (default 3) and `chat.goals.max_cost_usd` (estimated follow-up spend, default 20), with an organization picking within the company's cap. An agent's editor can keep goals off for its conversations (runtime policy `goals.enabled`). |
| `CONVERSATION_GOAL_ORG_IDS` | `[]` | Organizations enrolled before the `chat.goals` setting existed. They keep goals on until their company or organization saves a choice; new enrollment uses the setting. |
| `CHAT_STEER_ENABLED` | `true` | Emergency stop for instructions during a chat run. Who may use them is the Features setting of the company and the organization (on by default for personal and new company tenants). |
| `INDEPENDENT_CHAT_JOBS_ENABLED` | `true` | Installation-wide emergency stop for independent work (started by an agent or by the user). The installation offers it; a company and its organizations turn it on in Settings → Features (`agents.async_subagents`), with no `.env` edit or restart. |
| `CHILD_TASKS_ENABLED` | `true` | Installation-wide emergency stop for instructions to one running subagent (F04). On, a company and its organizations decide it in Settings → Features (`agents.async_subagents.child_instructions`, under `agents.async_subagents`). Off keeps every instruction route closed; children already bound to a run finish as before. |
| `CHAT_WORK_NOTIFICATIONS_ENABLED` | `true` | Installation-wide emergency stop for the notice in a user's notification inbox that work has ended (`chat.work_notifications` on the Features screens). It stops nothing else: with notices off, tasks are still accepted and their results still reach the conversation that started them. Notices queued before the stop are delivered. Each user picks which notices reach the inbox in Settings → Appearance (`chat.work_notifications.delivery`: all, only those that need the user, none). |
| `CHAT_STEER_ATTACHMENTS_ENABLED` | `true` | Lets an instruction for the working run ("apply now") carry attachments and resource references, handled as a run's own input. Set to `false` during upgrades until every API and worker process can read them (`docs/operator-setup.md` 10). `false` is the emergency stop: new ones are refused and accepted ones go to the next run with their files. |
| `TEAM_MESSAGING_ENABLED` | `true` | Enables questions and replies between assignments in one chat for personal and company accounts. Company, organization and both agents must allow the direction. Agent settings let owners disable parent and peer messages separately. |
| `TEAM_SPLIT_ENABLED` | `true` | Eligible chats with verified execution rights and checkpoints can start work and collect results separately. Waiting for a required reply releases the assignment slot. Turn this off to block new split assignments. |
| `TEAM_MESSAGING_BUDGET` | `1.00` | Cumulative reservation limit for team message delivery and automatic resumption per collaboration in USD. The development default is $1. Use the same value for the API and workers. Zero blocks new collaboration calls. Set input and output rates and token limits for each model. Automatic resumption requires enough remaining budget for the maximum charge. Existing spending limits and approvals still apply. |
| `INBOX_AGENT_SOURCES_ENABLED` | `true` | Agents may put input into a conversation: a background subagent's result, its parent's follow-up, a request from another conversation and its reply. Set `false` during a rolling upgrade until every server runs a version that reads these rows (`docs/operator-setup.md` 9.2), and as the emergency stop. Receiving cross-conversation requests also requires the user to opt in. |
| `INBOX_AUTO_RUN_LIMIT`, `INBOX_AUTO_RUN_COST_LIMIT` | `5`, `0` | Runs a conversation may start in a row without anything typed by its user, and what they may cost together (`0`: no ceiling). An organization can lower the count. |
| `TOOL_CONNECTION_CARD_ENABLED`, `TOOL_CONNECTION_WAIT_ENABLED`, `TOOL_CONNECTION_RUNTIME_ENABLED`, `TOOL_MANIFEST_PROMPT_ENABLED` | `true` | Tool connection cards, automatic continuation, in-run reconnection and tool prompts are enabled on fresh installs. Set individual switches to `false` in `backend/.env` and restart the API and both workers. New waits and in-run handling require cards. For upgrades with older clients, see [operator setup](docs/operator-setup.md) §14. |
| `OPENAI_PROMPT_CACHE_ORG_IDS` | `[]` | Initial organization list for OpenAI conversation cache routing. Company Settings → Models shows the effective list for that company. Save it there to migrate. A saved list (including an empty list) overrides this variable for new runs. Re-saving the same selection is idempotent. Choose “Use installation setting” to roll back. |
| `SKILL_SANDBOX_ENABLED` | `false` (`true` in the Docker stack) | Isolate skill scripts using OpenSandbox. No fallback to the host when the server is down. |
| `SKILL_SANDBOX_DOMAIN`, `SKILL_SANDBOX_API_KEY` | `127.0.0.1:18080`, empty | Sandbox server address and key. The Docker stack sets both (`opensandbox:8090`, a generated key). |
| `SKILL_SANDBOX_USE_SERVER_PROXY` | `false` (`true` in the Docker stack) | Reach the sandboxes through the server; needed when the backend runs in a container. |
| `SKILL_SANDBOX_IMAGE` | `python:3.12-slim` (`moldy-skill-sandbox:local` in the Docker stack) | Sandbox image. `moldy-skill-sandbox` also has Node 26.15.1 and the skill-node packages. |
| `SKILL_SANDBOX_CPU`, `SKILL_SANDBOX_MEMORY` | `1`, `512Mi` | Limits per sandbox. |
| `GUARDRAIL_PII_MODEL_URL` | empty (`http://pii-detector:8095` in the Docker stack) | Guardrail Korean model service and default for Settings → Guardrail model. Rules-only policies can use ko-pii. Text protection that requires the model holds affected requests if it is unavailable. |
| `GUARDRAIL_PII_MODEL_API_KEY`, `GUARDRAIL_PII_MODEL_TIMEOUT_SECONDS` | empty, `15` | Bearer key, only if the service sets `PII_DETECTOR_API_KEY`; request timeout. |
| `GUARDRAIL_DEFAULT_TEMPLATE` | `kr-minimum` | Default until a company saves its own guardrail policy. `kr-minimum` blocks secrets on input, redacts them on output and redacts card numbers. Other templates include `kr-default` (Korean identifiers and contacts), `kr-natural` (pseudonyms for names), `kr-strict` (block identifiers), `common-basic` (common rules only) and `kr-observe` (record only). Agents can select a different template or opt out. Set an empty value to apply rules only for agents with an explicit selection. An unknown name stops the run. |
| `MOLDY_BUILD_EXTRA_CA` | empty | Root `.env`, Docker only: a CA bundle the `pii-detector` image build trusts, for networks that inspect TLS. Not kept in the image. |

</details>

LLM keys are best added in the UI. In development, `OPENAI_API_KEY`,
`ANTHROPIC_API_KEY` and similar variables are copied into system credentials at
startup; production skips this. Tool keys (Tavily, Naver, Google) are described
in [docs/tool-setup-guide.md](docs/tool-setup-guide.md). Company, permission and
retention settings are listed in full in
[docs/org-authz-operations.md](docs/org-authz-operations.md) section 3.

## Testing

| Suite | Command | Typical time |
|---|---|---|
| Tests related to the files you are editing | `bun run test:related` | usually 1–2 min, longer on a busy machine |
| Fast checks before a PR (static checks and reviewed lists) | `bun run check` | about 2–4 min |
| Everything that needs no Docker | `bun run check:full` | as long as the backend unit suite |
| Backend unit (SQLite) | `cd backend && uv run pytest -n 4` (up to `-n 8` on a fast machine) | about 5–7 min |
| Backend lint | `cd backend && uv run ruff check .` (Ruff 0.16.5) | seconds |
| Frontend unit (vitest) | `cd frontend && bun run test -- --run` | about 2.5 min |
| Frontend checks | `bun run lint`, `bun run tsc --noEmit`, `bun run build` | a few minutes |
| Chosen PostgreSQL integration tests (needs Docker) | `bash scripts/run-isolated-postgres-tests.sh paths tests/integration/test_x.py` | about 1 min plus the tests |
| All PostgreSQL integration tests (needs Docker) | `bash scripts/run-isolated-postgres-tests.sh shard-1 --manifest <file>.json`, then the same with `shard-2`, `shard-3` and `shard-4` | 5–8 min per shard in CI |
| E2E (Playwright) | `cd frontend && bun run test:e2e` | depends on the project |

- To fix a PostgreSQL test that failed in CI, copy its name from the log behind
  `paths`, in quotes: `"tests/integration/test_x.py::test_name[param]"`. You can
  name several files or tests, relative to the current folder, the repository
  root or `backend/`.
- Use the four shards to run everything. `shard-1` to `shard-3` run four tests at a
  time, each worker with a database of its own. `shard-4` runs one test after another:
  it gets the files of `backend/tests/integration/time_sensitive.txt`, which can fail
  on a busy computer. With `MOLDY_PG_WORKERS=1` every shard runs that way.
- `all` runs the same tests in one go, one after another, but stops after 1,800
  seconds. That can be too short.
- Each of these commands starts a throwaway PostgreSQL 16 container, migrates it,
  runs the integration tests, and records what it created so it can be cleaned
  up. `paths` checks the cleanup itself. After a shard, check it with
  `cd backend && uv run python ../scripts/check-isolation-cleanup.py ../<file>.json`.
  `<file>.json` has to be a new file in
  `.omo/evidence/project-restart-consolidated-roadmap/`.
- The default pytest run leaves `tests/integration/` out. Run those tests with the
  commands above, because they need the database that the runner starts.
- Local E2E and [verify-moldy](.agents/skills/verify-moldy/SKILL.md) each start a private Portless HTTPS origin with run-scoped TLS. Use `E2E_PORTLESS=0` for fixed-port E2E.
- E2E uses a scripted model by default, so no LLM key is needed. See the [E2E coverage guide](docs/e2e-coverage.md) for lane and account setup.
- To check against a real model, set `LITELLM_BASE_URL` and `LITELLM_API_KEY` in the shell and run `bun run --cwd frontend test:e2e:live`. It costs model usage and makes at most 250 calls per run.
- CI runs the backend, PostgreSQL, type-check, frontend, OpenFGA model and E2E
  smoke jobs in parallel; a full run takes about 20 minutes.
- Running `bun install` at the repository root turns on the Git hooks.
- `bun run test:related` looks at the changes that are not committed yet, or at the whole branch when
  there are none. In the backend it runs the edited tests and those that use a changed module, the
  closest ones first and at most 30 files. In the frontend it runs every test that Vitest finds, so an
  edit to a shared file takes long, and it skips Vitest above 60 changed files. It leaves out
  PostgreSQL integration tests, E2E and the tests of `office` and `packages`.
- `git push` runs the static checks that the pushed files need, then the related tests. Each failure
  comes with its fix. The checks and fixes are listed in
  [scripts/pre_push_checks.py](scripts/pre_push_checks.py). The full suites run on PRs.
- GitHub closes an SSH connection that waits about six minutes for the hook. For a longer push use
  `GIT_SSH_COMMAND="ssh -o ServerAliveInterval=30" git push`.

## Documentation

| Document | Contents |
|---|---|
| [docs/docker-quickstart.md](docs/docker-quickstart.md) | Running the full stack with Docker Compose |
| [docs/operator-setup.md](docs/operator-setup.md) | Production setup, first operator, account mail, TLS, RLS |
| [docs/org-authz-operations.md](docs/org-authz-operations.md) | Rolling out organizations and OpenFGA permissions |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System architecture |
| [docs/PRD.md](docs/PRD.md), [docs/PRD-screens.md](docs/PRD-screens.md) | Product requirements and screens |
| [docs/design-docs/index.md](docs/design-docs/index.md) | Architecture decision records, including memory policy (ADR-025) and workflow execution (ADR-026) |
| [docs/exec-plans/index.md](docs/exec-plans/index.md) | Execution plans |
| [docs/marketplace-resources-prd.md](docs/marketplace-resources-prd.md) | Marketplace |
| [docs/agent-api.md](docs/agent-api.md) | Agent API |
| [docs/tool-setup-guide.md](docs/tool-setup-guide.md) | Keys for built-in tools |
| [docs/e2e-coverage.md](docs/e2e-coverage.md) | E2E coverage |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Developer conventions |

## Maintainers

| Maintainer | Role |
|---|---|
| [@YooSuhwa](https://github.com/YooSuhwa) | Project owner |
| [@ranian963](https://github.com/ranian963) | Lead maintainer: agent runtime, authorization, backend and frontend |

Review requests for new pull requests follow [`.github/CODEOWNERS`](.github/CODEOWNERS).

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security issues as described in
[SECURITY.md](SECURITY.md).

[MIT](LICENSE). Copyright (c) 2026 Moldy contributors.
