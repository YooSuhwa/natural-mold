# E2E Coverage Matrix

Living record of Playwright E2E coverage across Moldy's feature surface.
Update this whenever you add/change a spec or ship a user-facing feature.

The scripted `ag-ui-history-pagination.spec.ts` opens 11- and 50-turn private conversations, verifies page cursors and restores earlier turns even when the window regains focus during loading, searches the full conversation and sends another turn from the bottom. The Rooms browser scenarios cover independent room and thread read positions, restoration and membership changes. [Rooms acceptance plan](exec-plans/active/projects-rooms.md)


> Goal: every feature that *can* be tested end-to-end has a real E2E test.
> Mocks (`page.route`) are used only where determinism requires it (e.g. token
> usage numbers, third-party error paths); real third-party OAuth stays manual.

The scripted `share-link.spec.ts` publishes a company policy in an isolated installation and checks local redaction. It checks a phone number and email in stored chat history, after a reload,
and on the anonymous share page before revocation.

The protected HTTPS tests in `protected-files.spec.ts` open a shared transcript in a second tab,
navigate away, revoke the link, and navigate back in Chromium and WebKit. The shared page test
also exercises persisted page transitions independently of browser cache eligibility.
These file and tool scenarios explicitly turn off chat protection in the isolated test companies
and restore the previous effective configuration at teardown.

The isolated `tool-search.spec.ts` attaches 400 local HTTP tools, pins one in settings,
checks the first model request against the 10,000-token limit and finds a different tool
through search. The browser confirms the resolved name before approving. A loopback server
returns a synthetic book number only after approval. The capture lane covers all three steps.

## When GitHub runs these tests

A pull request runs what people do most, and `nightly-e2e.yml` (`Scripted E2E`) runs the whole
scripted suite after every merge to `main`. A failure on `main` opens or updates an issue
([CI watch](../.github/workflows/ci-watch.yml)). A job that hangs before its tests, for example in an
image build, is stopped by GitHub at its time limit. The run then ends as `cancelled`, like one that a
person or the next push cancelled. The watch asks GitHub for the reason and opens an issue for the
time limit only.

- **Pull request.** `pr-scripted-smoke` in `ci.yml` opens the main pages and goes through sign-in,
  creating an agent, chat, reconnecting, subagents, approvals, installing a skill, attachments,
  sharing, switching the organization, memory and schedules. Its list of specs is in the workflow.
  The conversational builder takes a minute per test and runs after the merge.
- **Four shards.** `frontend/scripts/e2e-shard.mjs` divides the spec files by the seconds recorded in
  `frontend/scripts/e2e-spec-seconds.json`. A new file counts as a usual one, so it needs no entry.
  The last job, `scripted-full`, compares the shards with the whole list and fails when a test ran
  in none of them or twice.
- **Four jobs of their own.** `independent-chat-jobs.spec.ts` needs other worker settings than the
  rest, and `account-mail.spec.ts` needs a test inbox and sign-up by mail.
  The [gateway model tests](#model-selection-recovery-and-spending-limits) use their own loopback server.
  `deep-research-upgrade-fallback.spec.ts` needs a backend with a search stand-in and an older skill
  package, which only `scripts/run-research-search-e2e.sh` starts. The job `research-search` runs
  that script.
- **Once a day.** `protected-chromium`, `protected-webkit`, `goal-notifications` and `org-authz-axe`
  start at 18:17 UTC. The shards join them only when no merge has tested that commit yet.
- **By hand.** `gh workflow run nightly-e2e.yml --ref <branch>` runs everything on a branch and does
  not hold up `main`. On `main` only the newest commit waits while another one is tested.
- **Left out.** Specs that need a real model (`LIVE_E2E_CASES` in `e2e-lane-contract.mjs`),
  screenshot tours and files whose name starts with `manual` are in none of these runs.
  `scriptedFullIgnore` in `playwright.config.mts` names them, and the specs that have a job of their
  own.
- **Time limit.** In CI Playwright stops after 30 minutes, so that the results up to then are kept.
  The log names the test that was running with `STOPPED`.

The last job prints the seconds of each shard. When they drift apart, record the new times:
`gh run download <run-id> --name e2e-spec-seconds --dir frontend/scripts`.

## Images

The full scripted, protected browser and capture jobs inspect seeded skill packages in the disposable database and run approved document generators in a separate offline container. The `hitl-reject` and `hitl-inbox` journeys of verify-moldy do the same. Install both images in the checkout used by the runner. The generated image IDs are local files. The goal and organization accessibility selections do not need those images.

```bash
# Linux x86-64, matching GitHub Actions
bash docker/skill-inspector/prepare-ci.sh
docker build --iidfile docker/skill-sandbox/e2e-image.id -f docker/skill-sandbox/Dockerfile .
```

On ARM64, use `bash docker/skill-inspector/install.sh <wheel-directory>` with the wheels listed in `docker/skill-inspector/SHA256SUMS` for the first step. The sandbox build is the same. `scripts/run-research-search-e2e.sh` needs the first image only. Missing inspection evidence blocks installation. The runner supplies the sandbox ID only to isolated scripted processes.

The closed-chat goal case approves the initial write and edit through the inbox, checks each resumed run, and downloads the verified file version. The separate filesystem suite checks denied access outside the conversation. The `skill-evaluation-actions` spec uses mocked quotes and checks cost and external processing consent. The scripted directory lookup never sends private input externally.

## Skill evaluation with OpenSandbox

After preparing the [inspector image](#images), run both browser journeys from
the repository root. The wrapper builds a separate sandbox per run and starts
a private PostgreSQL cluster, API, workers and Next.js app. Only model responses
are simulated. The synthetic model prices exercise the real quote and consent
checks, including separate command consent. No provider account is required.

```bash
bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh
E2E_FIXTURE_LOCALE=en bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh
```

The [evaluation recipe](../.agents/skills/verify-moldy/features/skill-evaluation.md)
covers running just the execution or editor journey and locating the evidence.
The [skill evaluation guide](qa/skill-agent-evaluation.md) maps the seven sets
of changes to regression tests, including worker interruption and settlement.

## How to run (owned throwaway stack)

Use Node 26.15.1, install locked dependencies (`uv sync --frozen` in backend,
`bun install --frozen-lockfile` at the root), and start Docker. From the repo root:

```bash
# Focused work: run only the changed feature specs first.
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/profile-check-r1.json \
  -- e2e/profile-personalization.spec.ts

# Once implementation is complete: one full scripted regression run.
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/full-regression-r1.json
```

Local scripted and live commands start a private Portless proxy at
`https://e2e-<run-id>.moldy.localhost:<port>`. Use the printed URL for this
run only. The frontend, API and proxy ports are selected together, recorded
in the manifest and checked on cleanup. The live provider egress proxy stays
separate. Each run issues an ephemeral certificate and pins its server key in
Chromium. No administrator access, global trust installation or shared dev
server is required. Browser tests verify a Secure HttpOnly session over Portless.
The local gateway forwards `/hooks` to the API so the displayed workflow
webhook and the external caller use the same HTTPS origin.

CI defaults to fixed ports. Use `E2E_PORTLESS=1` to opt in there or
`E2E_PORTLESS=0` locally for the fixed-port lane. Protected browser projects
always use their dedicated HTTPS runner. For interactive verification with
private PostgreSQL binaries and a scripted model, follow the
[verify-moldy skill](../.agents/skills/verify-moldy/SKILL.md).

E2E and PostgreSQL runners can overlap. The startup preservation check excludes
only disposable peers with both a runner name (`moldy-{e2e,pg,browser,inbox}-`
and a 24-character hex run ID) and a 64-character hex owner label. Those peers
can finish independently. Any other pre-existing container that disappears
still fails `foreign_containers_preserved`. Before provisioning, if a short-lived
document or OpenFGA test job is present, the runner polls up to 20 times at
half-second intervals. Jobs still present in the final snapshot are protected.
Each removal requires the exact
container ID and this run's owner token. Independent `verify-moldy` runs use
local PostgreSQL binaries and can run alongside E2E.

The scripted-full project enables `DOCUMENT_READ_V2` for the API and workers
so the composer can search attachments from other conversations. The attachment
spec checks the capability before exercising the picker. This does not enable
other protected document features or change the application defaults.

Manifest filenames must be new (the runner refuses to overwrite evidence).
The runner creates/migrates an owned PostgreSQL database, builds/starts isolated
backend and frontend processes, then removes owned resources even after failures.
Its manifest records selected/executed tests, failures and cleanup checks. Logs
are exported under `output/e2e-captures/`; they are not committed. No shared/main
DB migration, reused development server, or production credential is needed.

For a focused local diagnosis, set `E2E_LOCAL_TRACE=1` when invoking
`bash scripts/run-isolated-e2e-tests.sh` directly. This is limited to an explicit
scripted-full selection of design-baseline, chat-langgraph-v3,
chat-langgraph-v3-regressions, document-artifact-viewers, chat-interactions,
chat-run-lifecycle, chat-token-usage, draft-conversation-langgraph-v3 and
tool-approval (one or more).
The CLI still rejects Playwright trace overrides. CI, full runs, other specs
and live/manual tests do not opt in. Failed-test traces contain private test
data. They stay under the disposable frontend/playwright-artifacts directory,
outside the redacted export. To inspect them, use a private TMPDIR for that
run and copy completed trace.zip files to a mode-0700 directory under
output/e2e-captures before runner cleanup. Never upload raw traces.

The approval link has both minimum dimensions at 24px (mouse) and 44px
(touch), including when font fallback makes a Korean label narrow. The
LangGraph v3 approval reload checks wait for the accepted browser streams to
finish and for outstanding script, snapshot and read requests to settle.
The slow-stream reconnect test still reloads while streaming. The document
viewer test closes the preview before requesting an unrelated file so the
composer does not implicitly attach the previous file. Attachment search
follows DOCUMENT_READ_V2 independently of the optional conversion engines.

The conversation grant test also closes the auto-opened DOCX preview,
checks the next command has no resource context and verifies a second
tool result. Revocation requires a 204 response, removal of the chip and
an empty grants list. The client consumes any empty stream exposed with
a 204 so a dropped reader does not cancel the request in Chromium.
The token usage test provides an empty working document only for its
synthetic conversation and the versioned GET used by the composer.

The isolated stack signs in as 김서윤 (`seoyun.kim@example.com`) in 몰디 컴퍼니 / 제품기획팀.
Use names that describe the work, such as `회의 기록 도우미`, for resources visible in captures.
Use returned IDs or slugs for cleanup and for distinguishing resources across runs.

For dashboard, settings, chat and approval screenshots, prepare both [images](#images) and run the
localized capture in a fresh stack for each language. Use `ko` for 김서윤 / 몰디 컴퍼니 / 제품기획팀 /
일정 관리 도우미, or `en` for Seoyun Kim / Moldy Company / Product Planning / Scheduling Assistant.

```bash
locale=en # or ko
E2E_FIXTURE_LOCALE="$locale" bash scripts/run-isolated-e2e-tests.sh scripted \
  --project scripted-capture \
  --manifest ".omo/evidence/project-restart-consolidated-roadmap/fixture-names-$locale-r1.json"
```

The localized suite saves the agent, reloads a meeting agenda, approves a weekly report
in the inbox and rejects a second request in chat. It checks the DOCX download, the empty
artifact list after rejection and both decisions in the inbox. The browser checks visible
text and form fields for test labels and known placeholder strings before each screenshot.
Edit `backend/app/seed/e2e_examples.json` for the shared names and example prompts.

Use `E2E_CAPTURE_TOUR=1` on its own for the broader Korean tour. Its scripted model
resolves natural requests to the internal scenarios without adding markers to chat history.

## Gateway checks in the browser

### Chat, approvals and editing

These specs run in the regular `scripted-full` shards. The guardrail and approval tests change
company or agent policy while a conversation is in progress. They check the saved conversation
after the change and verify which rules a new request follows. The MCP and write tests use
local servers. A server can accept a form and then drop the connection before replying.
The test checks the receiver, the result shown to the user and the saved tool call, even after
the user reloads and sends a follow-up.

The credential and builder tests exercise a key change during a reply and recovery after
selecting an allowed company model. The workflow editor test compares a fresh member's input
and output tokens with the monthly total, daily row and downloaded CSV. Prices come from a
scripted model. No paid service is involved.

```sh
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/gateway-basics.json -- \
  e2e/gateway-basics-guardrails.spec.ts \
  e2e/gateway-basics-approvals.spec.ts \
  e2e/gateway-basics-mcp.spec.ts \
  e2e/gateway-basics-write.spec.ts \
  e2e/gateway-basics-credentials.spec.ts \
  e2e/gateway-basics-builder.spec.ts \
  e2e/gateway-basics-usage.spec.ts
```

### Model selection, recovery and spending limits

Run these files together or select a subset. The `scripted-full-gateway-models` job has its own
stack because it permits the API to contact a model server on loopback. The runner rejects
a selection mixed with unrelated files. Do not enable loopback destinations in a shared app.

Use this group to check model registration, price changes, retirement and automatic selection.
The local model can also return an error, resume serving or hand a request to a second route.
The tests compare saved replies and costs with the requests that reached the server, including
a blocked request, a connection check, a private chat, builder conversations and room messages.
With the default chat protection and a single model, the first message uses checkpoint recovery
and the approved write resumes with an execution receipt. The lease cases turn off chat protection
in the isolated organization, register a backup model and restore the original setting afterward.
The tests check the actual path before and after approval. On both paths, a missing response
stops the run and asks the user to check the outcome. The lease cases also verify that an HTTP 503
response lets the chat continue with a warning and leaves the original approval message free of
the unanswered-write flag. Each case checks one live approval announcement,
a persistent approval badge without a new announcement on reload, and a single submission after
a follow-up. An unanswered write has no retry or regenerate action. A new, unrelated reply still
allows regeneration.

```sh
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/gateway-models.json -- \
  e2e/gateway-models-routes.spec.ts \
  e2e/gateway-models-lifecycle.spec.ts \
  e2e/gateway-models-lease-write.spec.ts \
  e2e/gateway-usage.spec.ts \
  e2e/gateway-usage-private.spec.ts \
  e2e/gateway-usage-builder.spec.ts \
  e2e/gateway-usage-room.spec.ts
```

### Tool discovery, accounts and saved approvals

These files run in the regular shards. Check an agent's saved tool connection, the approval
inbox and the caller's conversation after the user edits, approves or refuses a request.
Compare the history of the parent conversation with the shared view. Exercise pre-approval
changes, scheduled runs, multiple accounts, removal of a default connection or a connected
member, saved pins and call limits.
These browser checks use local tools. The PostgreSQL tests cover concurrent approvals and
worker termination after a send. The workflow test checks the outer permission before the
workflow's own approval. The search test exercises pinning and discovery among 400 tools.

```sh
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/gateway-tools.json -- \
  e2e/gateway-approval-history.spec.ts \
  e2e/gateway-approval-inbox.spec.ts \
  e2e/gateway-approval-policy.spec.ts \
  e2e/gateway-approval-schedule.spec.ts \
  e2e/gateway-approval-tools.spec.ts \
  e2e/gateway-accounts.spec.ts \
  e2e/gateway-accounts-exit.spec.ts \
  e2e/gateway-accounts-search.spec.ts \
  e2e/gateway-accounts-limits.spec.ts \
  e2e/workflow-chat-tool.spec.ts \
  e2e/tool-search.spec.ts
```

### Input protection, credentials, reports and sharing

The regular shards cover the public API, workflow and scheduled inputs, the change from
observation to enforcement, and
expired credentials that must be renewed before use. They check the personal and company
audit views, usage reports, search recovery, the AI notice in chat and shared links, and
the agent registry. Check persisted state and what each role can see after returning.

```sh
bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/gateway-reports.json -- \
  e2e/gateway-controls-credentials.spec.ts \
  e2e/gateway-controls-reviews.spec.ts \
  e2e/gateway-controls-schedules.spec.ts \
  e2e/gateway-input-delivery.spec.ts \
  e2e/gateway-reports-audit.spec.ts \
  e2e/gateway-reports-notice.spec.ts \
  e2e/gateway-reports-routing.spec.ts \
  e2e/gateway-reports-usage.spec.ts
```

The new-company test uses the daily `protected-chromium` job. Run it with the protected
browser and local certificates described in this guide. Keep it out of the regular shards.

```sh
E2E_PROTECTED_HTTPS=1 bash scripts/run-isolated-e2e-tests.sh scripted --project scripted-full \
  --manifest .omo/evidence/project-restart-consolidated-roadmap/gateway-onboarding.json -- \
  e2e/gateway-controls-new-company.spec.ts
```

## Team messaging live selection, 2026-12-17

Run the live lane from the repository root with
`bun run --cwd frontend test:e2e:live`. It uses `E2E_LLM_BASE_URL` and
`E2E_LLM_API_KEY`, or the `LITELLM_BASE_URL` and `LITELLM_API_KEY` pair when both
are empty. It refuses an address or key on its own so that a key never goes to
another address. `E2E_LLM_MODEL` defaults to `claude-sonnet-5-5`.

The fixed live lane selects eight tests. Two of the original five remain in the lane. The other
three, in `operator-screens` and `agent-triggers`, call no model and run with the scripted suite.
The six cases in `team-messaging-live.spec.ts` each start three fresh conversations
with synthetic data. Listing them runs no models and needs no address or key.
A full run needs a separate allowance for the original tests and all eighteen
messaging rounds, including failed calls. Check the allowance before launching
the lane.

One live run sends at most 250 upstream attempts. Set `E2E_LLM_MAX_CALLS` to a
positive integer to change the cap. The proxy counts cancelled and failed calls
too. When it ends, the command prints how many calls the model answered, and
`호출 한도를 다 썼습니다` if the cap refused a request. Reserve a separate
allowance for each run and include prior attempts when applying a cumulative limit.
The live runner permits two simultaneous upstream requests. Up to six
additional requests can wait within their original 120-second deadline.
Cancelled requests leave the queue without forwarding their bodies.
For a dedicated local Portless pair, `E2E_LOCAL_SLOT=13` selects 3313 and
8313 while retaining the per-run HTTPS listener. Keep the same two-digit
slot in the environment when checking its cleanup manifest separately.
`E2E_DATABASE_SUFFIX=abcd_c` appends a label to the random database name.
Use up to 16 lowercase letters, digits or underscores, starting with a letter.

The isolated live seed uses a 32,768 token context and at most 8,192 output
tokens. `backend/app/seed/e2e_llm_models.json` lists the usable models and their
[public reference rates](https://platform.claude.com/docs/en/about-claude/pricing).
For `claude-sonnet-5-5` they are USD 2 per million input tokens and USD 10 per
million output tokens. The launcher stops before starting anything when the model
has no listed rate. Verify the actual gateway tariff separately. A zero or unknown
price cannot authorize a paid team wakeup.

In L03, only a first description line beginning with `공개 업무 범위 · ` declares
the public assignment shown to peers. Keep private data in the assigned
agent's instructions. L05 uses a one-time barrier under the owned run directory.
A reply must acknowledge the conversation, nonce, run and question before
cancellation. The worker rechecks permissions and cancellation after release.
The browser tests check UI and persisted history. Review model events,
checkpoint identities, delegation IDs and charges separately before accepting a run.

### Local candidate review, 2026-12-18

The product candidate was `f7f7e769464a26743e1530f6d501ef4f0ac83ad0`.
The final isolated run passed all 11 browser tests with one worker and no
retries. Cleanup passed. All 18 new conversations on `claude-sonnet-4-6`
had matching consumption, checkpoint and settlement records. An earlier run
passed the browser checks but only 17 conversations met the evidence check.
A report after the recipient's last model call remained in history. The
repeat used 18 fresh conversations and kept the earlier failure record.

The messaging cases accounted for 190 measured calls and an estimated
USD 4.575744 at the test rates. Across the full lane, the proxy counted 194
requests and the database recorded 193 spend events. The aggregate receipt
cannot identify the unmatched request. Provider billing remains unverified.

Q35 matched 41 functional cases, 12 regression cases and 18 model rounds.
Q36 used simulated failure signals and a manual stop. A late answer returned
HTTP 409, all 40 messages remained readable, and cancelling one child left
six running. Separate service tests verified the disabled control organization,
release of an undispatched reservation and retention of an uncertain charge
after dispatch. The final local index covers 43 functional cases, 12 regression
cases and 18 model rounds. It records automated evidence and local review.
Independent approval, cross-branch integration and remote CI remain separate.

Local evidence lives under `output/e2e-captures/20261218-agent-messages/<candidate>/`.
The index files have these SHA-256 digests.

| File | SHA-256 |
| --- | --- |
| `Q35.json` | `8bad5493fb3c4f157111dfc433871358a76be749371da7eb4b266c150bdbf2c2` |
| `index.json` | `8b0723293894be33f8f7af4ea497dde3b945544350b96abfa2e094b7cb0ea9f6` |

## Recorded model responses, 2026-12-24

`backend/tests/llm_contract/` replays answers of `claude-sonnet-5-5` from a LiteLLM
gateway through the model of a chat and the one of a leased run. When a new SDK or
LangChain version reads stream events, tool calls, prices or errors differently, these
unit tests fail without a key or a network call. They also compare the request that the
product sends with the recorded one. After an intended change, edit `request` in the
file and record it again.

`recorded/` holds real answers. `handwritten/` holds a dropped connection, an error
inside a stream and a refusal, which a recording cannot produce on demand.

Run the recorder from `backend` with `LITELLM_BASE_URL` and `LITELLM_API_KEY` set.
Every call is paid.

```bash
uv run python -m scripts.record_llm_contract --check  # 12 calls, about USD 0.02
uv run python -m scripts.record_llm_contract          # 60 calls, about USD 0.09
uv run python -m scripts.record_llm_contract stream   # one case, 5 calls
```

`--check` saves nothing. It names a case only after three answers in a row differ from
every format in its `shapes`, and then ends with exit code 1. The `guards` job of CI warns
when a recording is older than 60 days.

To add a case, write `recorded/<name>.json` with `about` and `request`, and with
`"status": 400` if the gateway must reject it. Then record it and list it in
`test_replay.py`. The repository is public, so use invented questions and read
the new file before you push it. The recorder asks for a new answer and stops when the
headers tell of a stored answer, a fallback or another model. It saves only the fields it
knows, with fixed values for IDs, times, signatures and error texts, and leaves out
`provider_specific_fields`, which the product ignores. It saves nothing when a call ends
with another status or when it finds another field, the name of another model, an address
or the key. `test_recordings.py` looks for the same in every file, except for the key,
which it does not know. The push hook runs it and the replay when a recording changes.

Response headers are not saved. The price of an answer that is not streamed comes in a
header, so the replay does not cover it.

### Skill evaluation recordings

`recorded/skill_evaluation/` contains real, non-streamed model replies for three
[invented tasks](../backend/tests/llm_contract/skill_cases.py). Each task has one trial
without a skill, one with the correct skill and one with a deliberately faulty script.
`wrong` means the script ran successfully but produced incorrect data. The recorder
keeps the grader's original response even when its explanation is inaccurate.
See [the cost and case review](qa/skill-agent-evaluation.md#실모델-응답을-녹화하고-다시-실행한-결과).

Run both forms of replay from `backend`. Neither calls a model or needs a provider key.
The second command uses Docker for an isolated OpenSandbox server.

```bash
uv run --frozen --extra dev pytest -q tests/llm_contract
bash ../scripts/with-test-sandbox.sh uv run --frozen --extra dev pytest -q -rs tests/external/test_recorded_skills_in_sandbox.py
```

The first replay blocks network access, uses a simulated command and checks the
selected tools, files, final answer, goal grade and rule results. The second executes
the same Python and Node scripts in the sandbox and checks the audit trail and cleanup.
Both substitute only recorded replies for model traffic. HTTP receipt and routing
headers are synthetic. A digest of each request binds the reply to the instructions,
tools, previous results and grading input. CI replays every turn and checks that
passing the exchanges back through the recorder reproduces those turns.

The generic chat recorder above does not refresh these trials. A separate 60-day
warning asks for review. To renew them after an intentional protocol change,
use the normal evaluation worker with isolated test data, an approved model, a fresh
quote and explicit consent. Keep the three [task definitions](../backend/tests/llm_contract/skill_cases.py)
and use `jobs("wrong")` for the faulty scripts. For each completed trial, collect
`(purpose, prepared_call.body, buffered_response)` in order at the
[transport](../backend/app/skills/intake/agent_transport.py) boundary in the isolated
measurement process. Use the response passed to `_reply`. Keep the tuples in memory.
The following step is offline. `hidden` contains the private values to exclude,
including the gateway key and host.

```python
from scripts.record_skill_evaluation import from_responses, save

recording = from_responses(job.slug, scenario, exchanges, hidden)
path = save(recording, hidden, folder=review_directory)
```

Review the staged file outside the repository before replacing its counterpart.
Check every answer and tool argument against the synthetic inputs. Reconcile usage
and cost with the trial ledger separately. Never publish the original requests,
headers or credentials. Rerun both replays. A changed digest requires investigation,
even if the score is unchanged.

## Member spending limits, 2026-12-04

The personal usage page now reports the current organization's billing month. Its cost,
token count, request count and average can be lower than the previous all-organization,
all-time totals. Filters apply to the history, chart and CSV. The legacy
`GET /api/usage/daily` still includes all organizations for the caller.

Run `bun run test:e2e:scripted --project=scripted-full e2e/member-usage-limits.spec.ts`
from `frontend/` with Node 26.15.1. Separate administrator and member sessions verify
weekly and monthly balances, mobile and keyboard interaction, a rejected submission,
and a provider call stopped on resume. The second scenario compares the chart, table
and downloaded CSV with the scoped API across both organizations and all three axes.
The third uses a priced scripted model to check settlement of 96,000 input tokens and
eight output tokens ($1), the remaining budget, each CSV and rejection after cache expiry.

Fresh installations allow weekly member writes by default. Before rolling upgrades,
set `WEEKLY_LIMIT_WRITES_ENABLED=false` everywhere until the schema (including
`i99_member_weekly_limit` and spend receipts), API, run and scheduler workers are
current. Remove that override to enable writes. Disabling writes allows explicit
clears and preserves enforcement of stored values on current workers. A month-only
worker can admit over-budget runs. Downgrading i99 drops the weekly column.
See [spend recovery](spend-recovery.md) for settlement delay and recovery limits.

## Guardrail recovery, 2026-11-28

An authenticated AG-UI HTTP check on isolated PostgreSQL 16 applied the company
`kr-default` template to a synthetic API key. The blocked turn made zero provider
requests. The next turn in the same conversation made one request to the live
OpenAI-compatible model and returned the requested marker. Its recorded request
contained the policy placeholder. The dummy key, original blocked text and block
notice were absent. The saved conversation contained the masked user input.
PostgreSQL recorded one block across both turns and one pseudonymization event
after the i55 migration. Provider-side policy refusal was not observed in this check.

## Run model

- **Scripted lane:** a throwaway backend plus the seeded `e2e_scripted` model.
  Chat flows run a real start→stream→create turn deterministically with **no LLM
  API key** (the scripted model is keyless — `credential_resolution` bypasses it).
- **Live lane:** uses dynamic ports locally (fixed mode `3200/8201`), a separate
  `moldy_e2e_live` or `moldy_e2e_live_*` database, a model address and key,
  and only its fixed compatible scenarios. It is never a substitute for the scripted
  regression lane.
- **Mock-only specs** layer `page.route` on top of the live backend. They must
  mock *every* endpoint the page touches — an unmocked call hits the real backend
  with fixture IDs and 422s, which the `errors` fixture flags as a console error.
- `PW_SKIP_BACKEND=1` is an optional pure-frontend mock mode (no backend booted).
- The seeded E2E user is a **super_user**, so operator-only screens (system
  credentials, system LLM, marketplace moderation, audit) are testable.
- The browser and isolated server processes use **UTC** on every host. Resource
  journeys initialize the existing onboarding-dismissed session flags; signup
  separately verifies that the welcome dialog opens and can be dismissed.
  This prevents fresh throwaway users' modal from hiding settings controls.
- CI exports validated failure receipts even when the test step fails.
  The JSON report includes bounded textual page state on failures; cleanup and
  secret scanning must pass before the workflow uploads the export.
- Run backend unit checks and the local browser lane sequentially. Cleanup
  checker tests require the lane ports to be idle and reject a running E2E stack.

## Status legend

| | meaning |
|---|---|
| ✅ | real — drives the live backend through the UI |
| 🟨 | mock — `page.route` fixtures (determinism-required) |
| 🟦 | smoke — page loads / dialog opens only, no flow |
| ❌ | none |
| 🔒 | manual-only (real third-party OAuth / external process) |

## Matrix

| Feature area | Route(s) | Router | Spec | Status |
|---|---|---|---|---|
| Session bootstrap | — | `auth` | `e2e/global-setup.mjs` (API login) | ✅ infra |
| Signup / onboarding / login / logout UI | `(auth)/login`, `(auth)/register` | `auth` | `auth` | ✅ |
| Profile personalization | `/settings` | `auth` | `profile-personalization` | ✅ name/initials/color/reset + avatar upload/render/delete |
| Dashboard / static pages | `/`, `/tools`, `/models`, `/usage` | — | `smoke` | 🟦 checks the active organization and company for single and multiple memberships |
| Approval inbox | `/approvals` | pending approvals | `design-baseline` | ✅ live inbox and two pending requests in both languages and themes |
| Workflow rejection, cancellation and webhook | workflow runs | workflows, approvals | `workflow-inquiry`, `workflow-starts` | ✅ confirms rejection, checks audit records and uses the public webhook through Portless |
| Agent creation pages | `/agents/new{,/manual,/template,/conversational}` | `agents`, `builder` | `smoke` | 🟦 |
| Conversational builder (real flow) | `/agents/new/conversational` | `builder` | `builder`, `builder-ag-ui` | ✅ verifies each approval stream through final approval, dressing the avatar and confirming it in one step, and recovery from failed status lookups |
| Agent settings — system prompt edit | `/agents/[id]/settings` | `agents` | `agent-settings` | ✅ |
| Manual creation — runtime policy | `/agents/new/manual` | `agents` | `agent-settings` | ✅ checks the selection before and after visiting the visual panel and the saved policy |
| Attach sub-agent | `/agents/[id]/settings` | `agent_subagents` | `agent-settings` | ✅ |
| Attach skill | `/agents/[id]/settings` | `agent_skills` | `agent-settings` | ✅ |
| Attach tool | `/agents/[id]/settings` | `agent_tools` | `agent-settings` | ✅ |
| Attach MCP tool | `/agents/[id]/settings` | `agent_mcp_tools` | `agent-mcp-attachment` | ✅ local MCP discovery, attach/reload/detach |
| MCP App refresh and revocation | chat | MCP bindings, public tool calls | `chat-mcp-apps` | ✅ checks widget removal, denied private reads and a tool record with redacted inputs and results after server deletion |
| **Subagent delegation run** | chat | `agents`, agent-runtime | `chat-langgraph-v3` | ✅ |
| Chat run lifecycle | `/agents/[id]/conversations/[cid]` | `conversation_runs` | `chat-run-lifecycle` | ✅ |
| Chat navigator + sort/view | sidebar | `conversations` | `chat-navigator`, `chat-navigator-live`, `smoke` | ✅ |
| Draft conversation | `/conversations/new` | `conversations` | `draft-conversation-langgraph-v3` | ✅ checks the saved reply before navigating back or opening a fresh draft |
| Markdown export and search | chat | `conversation_messages` | `chat-export-search` | ✅ checks both downloaded prompts and the exact match count |
| Archived chat history | chat | `conversation_messages` | `chat-compaction` | ✅ waits for the reply to be marked read, then checks read-only history before and after reload and a follow-up |
| Assistant focus | agent settings | private Assistant conversation | `assistant-side-chat` | ✅ uses separate agents for each case, waits for the recovered reply to finish and checks the mobile composer and focus return on both layouts |
| Rich chat reply | chat | `conversation_messages` | `chat-transcript-stability` | ✅ checks prompt continuity, formatted content and a decoded image before and after reload |
| Token usage hover | chat | `conversation_messages` | `chat-token-usage`, `chat-langgraph-v3` | ✅/🟨 |
| Document artifacts | chat | `artifacts` | `document-artifact-viewers` | ✅ |
| Branching (regenerate/edit) + feedback + multi-turn | chat | `conversation_branches`, `feedback` | `chat-interactions`, `chat-langgraph-v3-regressions` | ✅ checks the displayed reply's run ID after switching branches and reloading |
| Selected-text quotes and side chat | chat | `conversation_side_chats`, `conversation_runs` | `chat-side-chat` | ✅ numbered quotes with source text, comment preview, independent side run, return to main, save/reopen/reload, tablet/mobile draft preservation |
| Message attachments (upload on send) | chat | `uploads` | `message-attachments` | ✅ |
| HITL tool approval (approve / reject) | chat | `conversation_messages` | `document-artifact-viewers` (approve), `hitl-approval` (reject) | ✅ |
| Credentials (user) | `/credentials` | `credentials` | `credentials` | ✅ (create only) |
| Skills | `/skills` | `skills` | `skills-management`, `skill-export` | ✅ text skill creation and source, named row selection, bulk deletion and versioned package download |
| Skill builder approvals | chat | `skills` | `skill-builder-chat` | ✅ separate approvals for draft tests and saving, session consent, replay and source conflicts |
| Tools | `/tools` | `tools` | `tools-catalog` | ✅ creates an HTTP tool from the localized catalog |
| Models (discover/ranking/test/fallback) | `/models` | `models` | `models-discover`, `model-ranking`, `model-test`, `model-fallback` | 🟨 |
| MCP registry / wizard / health | `/mcp-servers` | `mcp`, `health` | `mcp-registry`, `mcp-server-wizard`, `health-check` | ✅/🟨 |
| MCP Atlassian OAuth | `/mcp-servers` | `mcp` | `manual-atlassian-oauth` | 🔒 |
| Spend dashboard | `/usage` | `usage` | `spend-dashboard` | 🟨 |
| Schedules / triggers | `/agents/[id]/settings` (schedule tab) | `triggers` | `agent-triggers` | ✅ (create + render + stop condition) |
| Live LLM instruction quality | chat | `conversation_runs`, agent-runtime | `agent-live-quality` | ✅ exact marker + required Korean terms, persisted and rendered |
| Public share link | `/shared/[id]` | `shares` | `share-link` | ✅ |
| Marketplace browse + install/update | `/marketplace` | `marketplace` | `marketplace`, `marketplace-install-lifecycle` | ✅ fresh member install and Open link, credential setup recovery, new-copy default and explicit overwrite |
| Marketplace publish/moderation | `/`, `/mcp-servers`, `/settings/marketplace-admin` | `marketplace` | `marketplace-publish-moderation` | ✅ Agent publish/approve, MCP publish/disable, member denial |
| Memory controls | `/settings/memory` | `memory` | `memory-controls` | ✅ |
| Agent API deployment | `/settings/agent-api` | `agent_api` | `agent-api` | ✅ |
| Audit trail | `/settings/audit` | `audit` | `audit-trail` | ✅ |
| System credentials / System LLM | `/settings/system-*` | `credentials`, `system_llm_settings` | `operator-screens` | ✅ |

## Status & next up

**Done (real E2E, green):** auth (login/signup/logout) · conversational builder
(scripted System LLM) · agent-settings (system prompt + attach tool/skill/sub-agent) ·
agent-triggers (interval + stop condition) · share-link (publish + logged-out read-only + update + revoke)
· marketplace (catalog + install) · **agent-api (deploy + issue key + revoke)** ·
**memory-controls (record CRUD + write-policy)** · **audit-trail (agent.create
surfaces)** · **operator-screens (System LLM render + system-credential
create/delete, super_user)** · **message-attachments (composer attach → upload
on send)** · **hitl-approval (reject an execute_in_skill interrupt)** · the 4
stale fixes · **chat-langgraph-v3 (LangGraph v3/Deep Agents runtime path: state, HITL approve,
subagent delegation, artifacts, usage, replay, history, share)**.

**New coverage (2026-09-08):** profile personalization uses a separately registered
member, not the shared seed account. MCP attachment uses the local FastMCP fixture
with real discovery, not an external MCP dependency. Marketplace tests drive
Agent/MCP publish wizards and operator decisions, reject ordinary-member access,
recover a skill installation from `needs_setup` with a credential binding, and
require explicit overwrite before replacing dirty local edits. The live lane also
persists and renders a constrained real-model response with an exact marker and
required Korean terms.

**Remaining validation:** a real third-party OAuth consent/callback run remains
manual. Automated tests cover OAuth state, PKCE, callback/token handling and
ownership guards, and the backend suite covers broader Agent/MCP/Skill Marketplace
dependency and credential-binding combinations; not every provider-specific
consent screen or Marketplace permutation has its own browser scenario. Long-running
multi-worktree scheduler ownership is covered separately by focused unit and
disposable-PostgreSQL leadership-handoff tests; it is not a browser E2E surface.

### Marketplace and live-LLM evidence (2026-09-08)

- Focused `marketplace-install-lifecycle`: **1 passed, 0 failed, 0 skipped** in
  61.3 seconds. It creates a credential-requiring package skill, installs it as
  `needs_setup`, reuses the same installation/resource after binding a credential,
  marks the installed copy dirty through a real file edit, publishes version 2,
  and explicitly overwrites the local edit. Manifest:
  `.omo/evidence/project-restart-consolidated-roadmap/e2e-scripted-33800-1788864693241.json`.
- Focused Marketplace/OAuth backend contracts: **302 passed**. This includes
  install/update/concurrency, Agent/MCP/Skill payload and secret policies, OAuth
  state/PKCE/callback/token handling, MCP OAuth, and ownership boundaries.
- `live-manual`: **5 passed, 0 failed, 0 skipped, 0 flaky** in 65.7 seconds,
  including `agent-live-quality`. The egress receipt recorded successful real
  chat-completion calls; bounded 429s from optional concurrent generation are
  accepted only when at least one 2xx exists. Manifest:
  `.omo/evidence/project-restart-consolidated-roadmap/e2e-live-69553-1788865842244.json`.
- The live runner had two stale contracts fixed during validation: the canonical
  inventory still required four cases after the fifth was added, and the egress
  child was given an explicitly invalid dynamic-port value. The proxy now sends
  fixed non-secret `Accept`/`User-Agent` headers required by the upstream WAF while
  continuing to strip arbitrary client headers and keep the API key proxy-owned.
- The final post-change `scripted-full` run completed with **154 passed, 3 skipped,
  1 failed** in 8.3 minutes. Its only failure was an immediate `/files` lookup racing
  the attachment-to-message indexing transaction in `chat-commands-context`; the
  helper now uses a bounded state poll, and the focused rerun passed **1/1** with
  complete cleanup. Per the validation policy, the expensive full lane was not
  repeated. Manifests: `e2e-scripted-88939-1788866457514.json` and
  `e2e-scripted-5641-1788867080905.json` under the evidence directory above.

### Resource regression evidence (2026-09-08)

- Focused `scripted-capture`: **6 passed, 0 failed, 0 skipped, 0 flaky**.
  Manifest: `.omo/evidence/project-restart-consolidated-roadmap/docs-e2e-resources-r4.json`.
  The runner confirmed secret-safe export and full owned-resource cleanup.
- Captures: seven states at 375/768/1280 × 960, **21 PNGs**, under
  `output/e2e-captures/20260908-docs-e2e-resources-r4-9a227ad7da47/`.
  These are viewport-resize snapshots of desktop-driven flows, not three
  independent mobile interaction runs or pixel-regression baselines.
- Fixed during the new tests: owner-readable disabled marketplace items remained
  in the operator approval queue after a successful disable and refetch.
  `useModerationQueue` now projects published candidates only; the raw owner
  catalog data is preserved. The new hook suite was red before this fix and
  green afterward (3 tests); browser disable → reload → absence also passes.
- **Responsive follow-up completed:** `DialogShell` now retains a 1rem viewport
  gutter, the tool/skill picker changes to one column below 1024px, and the current
  selection height stays bounded so discovery remains reachable. Profile and
  moderation copy preserve Korean word boundaries, narrow moderation actions reflow,
  and the last settings admin item no longer overlaps the fixed utility footer.
- Final focused `scripted-capture`: **6 passed, 0 failed, 0 skipped, 0 flaky**.
  Manifest:
  `.omo/evidence/project-restart-consolidated-roadmap/mobile-tablet-resources-final-r2.json`.
  Captures: **21 PNGs** at 375/768/1280 × 960 under
  `output/e2e-captures/20260908-scripted-capture-d8351b67dfb8/`. Automated checks
  enforce document/dialog horizontal containment and settings-sidebar tail
  containment. Two fresh, independent visual reviews inspected all 21 images and
  returned PASS. This is focused responsive evidence, not a full-suite rerun or a
  pixel-regression baseline.
- One full `scripted-full` pass selected 149 runnable tests plus three declared
  skips: **148 passed, 3 skipped, 1 timed out** in 8.9 minutes. The sole failure
  was `model-fallback`: its native `<summary>` was repeatedly replaced while a
  pointer click waited for geometric stability. The spec now uses retry-bounded
  native keyboard activation (no sleep or forced click); its isolated rerun
  passed **1/1 in 49.9 seconds**. Per the agreed validation policy, the expensive
  full lane was not repeated after this test-only stabilization. Manifests:
  `docs-e2e-final-full-r1.json` and `docs-e2e-model-fallback-stable-r1.json`.

**Notes for the remaining HITL/attachment nuances:**
- HITL *approve* is exercised by `document-artifact-viewers` (`approveExecuteInSkill`);
  `execute_in_skill` carries a **default** interrupt policy (tool risk metadata),
  so no per-agent middleware config is needed — attaching a skill is enough.
- Message attachments link to the **conversation**, not the message
  (`chat_service.link_attachments_to_conversation` leaves `message_id` null), so
  the messages API never echoes them; verify the upload write + retrievability
  instead of a message-linked attachment.

**How to continue (fresh session):** use the owned runner above. It clears live
LLM configuration for scripted runs and seeds the scripted System LLM; do not
depend on main `.env` contents. Add a spec under `frontend/e2e/`, run its focused
scenario, and update this matrix. Inspect the exported execution logs on failure.
Keep mocks only where determinism requires them. Do not repeat the full suite
after each individual edit.

## Gotchas

- **CSRF in test-body POSTs.** `beforeAll`'s `request` is worker-scoped; a
  `test`'s `request` is test-scoped with a different `moldy_csrf` cookie. Doing a
  mutating call (POST/DELETE) in a test body needs a fresh `login(request)` in
  that test so the `X-CSRF-Token` header matches the context's cookie. GETs are
  fine (no CSRF). This is why most specs do their writes in `beforeAll`.
- **Triggers need `identity_mode: 'fixed'`** on the agent (credential then comes
  from the model default).
- **Text skills** need SKILL.md frontmatter (`name:`) in `content` to create.

## Constraints

- **Scripted tests do not measure LLM judgment quality.** The isolated lane seeds
  a scripted `text_primary` System LLM via `seed/e2e_scripted_model.py` for builder
  availability. Actual builder/assistant generation quality needs a separate live
  evaluation with valid `E2E_LLM_*` credentials. Manual/live/capture-only scenarios
  are excluded by the project catalog, not silently treated as scripted passes.
- Everything that does not require an LLM *decision* (CRUD, attach/detach,
  navigation, schedules, share, marketplace install) is fully real via the live
  throwaway backend.

## Changelog

- 2026-09-08: added Marketplace credential-setup and dirty-update lifecycle E2E,
  a real-model instruction-quality gate, five-case live-lane contracts, and
  CloudFront-compatible secret-isolating egress headers. External provider OAuth
  consent remains manual; its internal state/PKCE/callback/token contracts are
  automated.
- 2026-09-08: added six UI/API-backed scenarios for profile personalization (2),
  MCP attachment (1), and marketplace publication/moderation (3). Updated the
  runner instructions and corrected stale marketplace route/System LLM claims.

- Added `chat-langgraph-v3` spec: creates scripted parent/child agents, drives
  the `NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3` path through live todos, HITL
  approve, delegated subagent output, generated artifacts, token usage tooltip,
  reload/replay, thread history, SDK cancel, and public share rendering. The
  top-level SDK `POST /threads/{id}/history` route is now expected to exist; E2E
  no longer masks 404s from that endpoint. The spec also catches React duplicate
  key warnings from repeated LangGraph/subagent message ids, and fails if
  post-approval final assistant text is lost by flattening SDK `messages` tuples.
- Added `agent-api` spec: deploy a fixed-identity agent (only fixed identity is
  eligible — `AGENT_API_FIXED_IDENTITY_REQUIRED`), issue a server key through the
  create dialog (one-time secret revealed), then revoke it — each step verified
  via `/api/agent-api/*`. 1 test, full UI journey.
- Added `memory-controls` spec (2): create → edit → delete a user memory through
  the form (pinned to the record by `data-testid="memory-item-<id>"` so content
  edits don't move the locator), each verified via `/api/memories`; plus a
  write-policy change persisted via `/api/me/memory-settings`. Memory is enabled
  by default, so the policy select is interactable without a precondition.
- Added `audit-trail` spec: creating an agent emits `agent.create`; the personal
  audit log (action filter is **exact match**) surfaces the row by its unique
  target-name snapshot. 1 test.
- Added `operator-screens` spec (2, super_user): System LLM renders the
  seed-configured LiteLLM slots (operator banner + `텍스트 기본 모델` +
  `설정됨` + `[e2e] LiteLLM`, cross-checked via `/api/system-llm-settings`); and
  a real system-credential create (OpenAI via the shared catalog modal, posts to
  `/api/system-credentials`) + delete (native `confirm()` → `dialog.accept()`).
- Added `message-attachments` spec: the composer paperclip opens a native file
  chooser (`waitForEvent('filechooser')`); on send the file is uploaded
  (`POST /api/uploads` → 201) and is retrievable via `GET /api/uploads/{id}`.
  Gotcha: attachments link to the conversation, not the message (`message_id`
  stays null), so the messages API never echoes them — assert the upload write.
- Added `hitl-approval` spec: `execute_in_skill` interrupts by default; rejecting
  the approval card (`거부` → `거부 확인` → `거부됨`) skips the tool, so no
  document artifact is produced. Complements the approve path in
  `document-artifact-viewers`. Setup mirrors the document spec (install the
  seeded `docx-document` skill, attach it, drive the scripted model via E2E_DOCX).
- Added `auth` spec: login (success + wrong-credentials error), signup
  (new user auto-login), logout from the user menu. 4 tests, real backend.
- Added real-LLM provisioning via `seed.e2e_llm` (E2E_LLM_* env → openai_compatible
  system + user credentials, Model, System LLM text_primary/fallback). Verified a
  real chat turn POSTs to the gateway (200) on a freshly-recreated DB.
- Added `agent-settings` spec: edit system prompt + save, attach a sub-agent +
  save. Both verified persisted via the API. 2 tests. (tool/skill/MCP attach next —
  the tools dialog distinguishes create-new from attach-existing.)
- Added `builder` spec: `?initialMessage=` drives the conversational builder; it
  creates a session and runs the multi-phase pipeline against the real System LLM
  (LiteLLM). Asserts the template-driven progress tracker (stable), not LLM prose.
- Extended `agent-settings` with skill attach (3 tests total). The tools/skills
  dialog attaches existing items via a per-row "{name} 추가" button; text skills
  need SKILL.md frontmatter (`name:`) in their content to create via the API.
- Added `share-link` spec: send a message, publish, open `/shared/{token}` in a
  logged-out context (read-only), then revoke -> public GET 404s.
- Added `marketplace` spec: catalog renders seeded skills; installing one creates
  an independent copy (`installed_skill_id`); the "설치됨" tab reflects it.
- Added `chat-interactions` spec (4): regenerate forks a sibling branch +
  BranchPicker `<n/2>` navigation; editing a user message forks a branch; thumbs
  feedback POSTs; multi-turn keeps both exchanges. Gotchas: regenerate/edit need
  the prior run idle (`GET /runs/active` == null); the messages API returns only
  the **active** branch (siblings = `branch_total` metadata, not extra messages),
  so assert on the picker; the inline edit composer is the `textarea` with no
  placeholder; action-bar buttons are opacity-0-on-hover but still clickable.
- Extended `agent-settings` with tool attach (4 tests): `tavily_search` needs no
  per-tool credential, so it's the easiest attachable tool; My Tools tab uses the
  same per-row "{name} 추가" button as Skills.
- Added `agent-triggers` spec: create an interval trigger via the API, verify it
  renders in the settings → 스케줄 tab ("매 N분"). Gotcha: triggers require the
  agent to be `identity_mode: 'fixed'` (AGENT_IDENTITY_REQUIRES_FIXED); the
  credential is then resolved from the model's default. AgentCreate has no
  `llm_credential_id` field — bind via the model default or a separate call.

- Stood up runnable throwaway stack; baseline 41✅ / 4✗ / 8 skipped.
- Fixed `draft-conversation` (×3): navigator control is now `button "새 채팅"`
  (was `button "새 대화"`); switched the agent to the keyless scripted model so
  the first-message flow is deterministic.
- Fixed `chat-token-usage` (×1): added the missing `GET /api/conversations/{id}`
  mock (the page fetched conversation detail → 422 with the live backend).
- Removed redundant `frontend/pnpm-workspace.yaml` (duplicated root's
  `ignoredBuiltDependencies`) that broke all `pnpm`-from-frontend commands,
  including the documented `cd frontend && pnpm test:e2e`, on pnpm 9.15.
