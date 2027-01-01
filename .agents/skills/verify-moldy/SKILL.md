---
name: verify-moldy
description: Drive the real Moldy web app (Next.js frontend + FastAPI backend + Postgres) in a throwaway, port/DB-isolated stack and prove a change works the way a user sees it — login, agent creation, chat streaming, HITL approval — with screenshots, ARIA snapshots, traces and API cross-checks. Use after changing UI or backend behavior, when asked to "verify in the app", "show it working", or when unit/E2E tests pass but you need user-path proof.
---

# verify-moldy

Each run owns a PostgreSQL cluster, FastAPI, both job workers, a Next.js source
mirror and a private loopback Portless HTTPS proxy. The web app and API share
one origin, `https://verify-<nonce>.moldy.localhost:<port>`. No shared proxy,
system trust change, developer database or main checkout environment is needed.
The run lives in `.verify-moldy/runs/<RUN_ID>/`. The prepared work directory
`.moldy-test-run.verify/` holds the copied frontend, build output, backend data
and short-lived TLS material. Chromium trusts just this server key. Node and curl
use the run CA. Use `drive.mjs --headed` for interactive inspection. A regular
browser will not automatically trust the temporary certificate.

What makes it keyless: the backend runs with `MOLDY_DISABLE_ENV_FILE=true`, a fresh
`ENCRYPTION_KEYS`/`JWT_SECRET`, `E2E_SCRIPTED_MODEL_ENABLED=true` (model
`e2e_scripted/document-artifact-scripted`) and `E2E_SEED_USER_ENABLED=true` (a
per-run super user). No real LLM is called. A plain chat message gets the sentinel reply
`E2E scripted document model is ready.`; marker phrases trigger tool calls (see
`backend/app/agent_runtime/e2e_scripted_model.py`, e.g. `mcp 도구 사용 승인 HITL`).

All commands below are run from the repo root. `S=.agents/skills/verify-moldy/scripts`.

## Requirements

- Postgres 16 binaries (`brew install postgresql@16`; override path with `VERIFY_PG_BIN`).
  Each run gets a private cluster in `runs/<RUN_ID>/pg`, loopback TCP only. No docker.
- Use Node from `.node-version`, Bun from the root package manifest, and Python from
  `backend/.venv`. Run `bun install --frozen-lockfile` at the root,
  `cd backend && uv sync --frozen` and `cd frontend && bun run playwright install chromium`
  from the root in separate shells.
- Run where PostgreSQL shared memory and Chromium processes are available.
- `curl`, `lsof`, `python3` on PATH.
- Only for `hitl-reject` and `hitl-inbox`: Docker and both images from
  ["Images"](../../../docs/e2e-coverage.md#images), prepared before `up.sh`.

The backend environment must match the current lockfile, not merely exist. For example,
`ModuleNotFoundError: ko_pii` during migration means dependencies need syncing; clean up
the failed run before retrying. Dependency installation is separate from `up.sh`.

## Launch

```bash
bash $S/up.sh                         # Korean fixtures and UI
E2E_FIXTURE_LOCALE=en bash $S/up.sh   # English fixtures and UI
```

Start a separate run for each language. Use its run ID with `drive.mjs --run` so the
browser locale and saved fixture names come from the same run.

The launcher migrates only its own database. The workers consume only that
database's queues. It uses the same source mirror preparation as the E2E runner.
Startup automatically cleans up on failure. Check the logs before retrying.

Ready = `up.sh` exits 0 after printing `healthy:` and `RUN_ID=...`. It takes 1–3 min
(the first Next compile dominates). For doctor, drive and down, the explicit ID
takes precedence over `VERIFY_RUN_ID`, then `.verify-moldy/current`. Only an omitted
ID uses these defaults. Empty, invalid or extra arguments fail before any action.
`drive.mjs` accepts both `--run ID` and `--run=ID` and rejects a changed Git HEAD.
A missing or cleaned run never redirects to another run. Use explicit IDs for parallel work.
Run state (ports, process groups, start times, Postgres data dir, seed credentials)
is in `runs/<RUN_ID>/state.env` (mode 600).

Several runs can coexist (distinct ports/DB/dist dirs). Never point a journey at a
server you did not start with `up.sh`.

## Doctor

```bash
bash $S/doctor.sh [RUN_ID]
```

Read-only. Checks: Postgres cluster running and accepting TCP, workers, proxy, backend and frontend process groups alive, each port's
listener belongs to *our* process group, `/api/health`, `/login` renders and repo HEAD
unchanged since launch. A read-only PostgreSQL transaction checks the cluster path,
seed user's password hash and scripted model using a private `pgpass` file.
Use the `auth-login` journey to exercise login and session creation. Run it first whenever
anything looks off; on failure read `runs/<RUN_ID>/logs/*.log`.
A HEAD mismatch means the backend (no `--reload`) is serving old code: `down.sh` + `up.sh`.
Both backend and frontend verification use the code at launch; restart the stack after
changing source files. Frontend hot reload only observes the disposable snapshot.

## Drive

```bash
node $S/drive.mjs <journey> [--run RUN_ID] [--headed] [--video]
```

`<journey>` is a name from `journeys/` or a path to your own `.mjs`. Shipped journeys:

| journey | feature file | proves |
| --- | --- | --- |
| `auth-login` | `features/auth-login.md` | wrong password rejected, seed user opens the dashboard from the main conversation |
| `agent-create-manual` | `features/agent-create.md` | `/agents/new` → 직접 만들기 → 저장 persists |
| `chat-send` | `features/chat-send.md` | composer send → streamed reply → survives reload + API |
| `hitl-inbox` | `features/hitl-approval.md` | approve a weekly report, check the DOCX preview, reject a second request and verify both decisions |
| `hitl-reject` | `features/hitl-approval.md` | approval card → 거부 → tool never ran |
| `skill-evaluation` | `features/skill-evaluation.md` | install an inspected package, run selected cases in OpenSandbox, open records, save feedback and cancel both kinds of evaluation |
| `skill-evaluation-policy` | `features/skill-evaluation.md` | switch skill execution evaluations off and on as a company admin, preserve intake policy and reload on desktop and mobile |
| `skill-evaluation-edit` | `features/skill-evaluation.md` | edit during save, reconcile concurrent edits and rescue a draft after the other editor hides the set |
| `skill-approval-settings` | `features/hitl-approval.md` | save and reload approval settings on desktop and mobile |
| `skill-approval-replay` | `features/hitl-approval.md` | opt-in fixture for document and image approvals, cancellation and recovery |
| `skill-approval-workflow` | `features/hitl-approval.md` | opt-in fixture for workflow approval across worker restart |
| `skill-approval-rollout` | `features/hitl-approval.md` | opt-in fixture for staged activation, rollback and receipt lookup |

Run the policy journey with the regular stack. Start the execution or editing journey with `bash "$S/skill-evaluation.sh" <journey>`.
It creates the private OpenSandbox instance and runs up, doctor, drive and down
for one run ID. Omit the name to run both journeys in sequence. See the
[evaluation recipe](features/skill-evaluation.md) for the inspector prerequisite.

For a change not covered, write a journey file (put scratch ones anywhere; promote
durable ones into `journeys/` and the feature map). Contract:

```js
export const options = { loggedOut: false }          // optional
export default async function ({ page, api, step, expect, scriptedModelId, installDocumentSkill, state }) {
  // page: Playwright Page, baseURL = APP_URL, already logged in as the seed user
  // api.get/post/patch/delete('/api/...', body) -> JSON; CSRF header is added for you
  // installDocumentSkill() -> id of the inspected docx-document skill for skill_ids
  // step('name') -> numbered screenshot + ARIA snapshot + steps.jsonl line
  // return value is stored in result.json as `output`
}
```

Selectors: prefer `getByRole`/`getByText` with the Korean UI copy (locale `ko-KR`),
`#login-email`/`#login-password`, `textarea[data-moldy-composer-input="true"]`,
`[data-moldy-message-role="user|assistant"]` filtered by `hasText`. Copy lives in
`frontend/messages/ko.json`; existing specs in `frontend/e2e/` are the best selector source.
Give backend-dependent assertions 15–60 s timeouts.

## Evidence

Each drive writes `runs/<RUN_ID>/evidence/<journey>-<timestamp>/`:
`result.json` (status, error, output, rev), `NN-<step>.png`, `NN-<step>.aria.yml`,
`steps.jsonl`, `console.jsonl` (console errors/warnings, page errors, HTTP 5xx),
`trace.zip` (`cd frontend && bun run playwright show-trace <path>`). `--video` adds
`video.webm`, which marks every click. Passwords show as dots, but any other text you type is readable. Exit code 0 requires a successful journey, a Portless health response, the expected
origin and a Secure HttpOnly host-only session cookie. Uncaught page exceptions,
HTTP 5xx responses, a failed ARIA capture or a missing trace fail the run even
when the journey assertions complete. Treat traces and state as
private because they can contain test credentials.

Proof standards:
- Drive the real user path in the browser. API calls are for preconditions and for a
  second, read-only view of the result — never for the action being proven.
- Capture the action and the resulting state (`step()` before and after), not only the end.
- Confirm side effects: reload and re-read, or check the API (rows persisted, artifact
  absent/present, run idle).
- Do not use `E2E_TEST_HELPERS` endpoints or internal setters as the action.
- An empty `console.jsonl` is part of a clean pass; report anything in it.
- `step()` preserves the caret during capture to avoid racing React hydration.
  Shared examples come from `backend/app/seed/e2e_examples.json`. Capture steps check visible text and form fields for test labels and known placeholder copy. Diagnostic failure screenshots remain available. Screenshots hide the Next.js development indicator so the account name stays visible. Expected login 401 console errors are
  retained too; distinguish them from unexpected application errors in the report.
- The scripted model replaces the LLM only. Behavior that depends on real model output
  needs the live lane (`frontend/e2e`, `E2E_LANE=live`), not this skill.

## Show it in the pull request

A pull request that changes a screen shows the result in its Verification section: an image
when one screen tells the story, `--video` when it takes several steps. Name the files in the
body and let `gh` upload them. It swaps each path for the address of the upload.

```markdown
![The draft is still in the composer after a failed send](03-send-failed.png)

![](video.webm)
```

```bash
gh pr create --title "fix(chat): keep the draft after a failed send" --body-file body.md \
  --attach 03-send-failed.png --attach video.webm
```

Paths are relative to the body file. A video needs a paragraph of its own to become a player.
`gh pr edit` takes the same options. Videos up to 10 MB upload on every GitHub plan.

The repository is public and an upload cannot be deleted. Open every image and watch the whole
video first. Never upload `trace.zip`, and leave out the broken screen of a security fix.

## Cleanup

```bash
bash $S/down.sh [RUN_ID]
```

Before signalling each recorded group, verifies its leader, start time and working
directory. If ownership cannot be verified, the script retains the run for inspection.
Otherwise it stops this run's Postgres cluster
(`pg_ctl -m fast stop`), deletes the PostgreSQL data and `.moldy-test-run.verify/` including the private TLS key and pgpass, and writes
`runs/<RUN_ID>/CLEANED`. `evidence/` and `logs/` survive. Idempotent; run it after a
failed `up.sh` too. A stop or deletion failure exits nonzero without claiming cleanup.
Never `pkill node`/`uvicorn` or `docker rm` by pattern.
Old evidence: `rm -rf .verify-moldy/runs/<RUN_ID>` when no longer needed.

## Feature map

`features/README.md` indexes the user-facing features and their recipes. When you change
a feature, update its file; when a journey breaks because the UI changed on purpose, fix
the journey and the map together.
