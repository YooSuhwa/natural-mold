# Tool approval (HITL)

When an agent with a skill calls a risky tool (`execute_in_skill`), the run pauses on an
approval card. The user approves, edits, or rejects; a rejected tool never executes.

## Sub-features

- `skill-approval-settings` changes a path on desktop and mobile, then reloads to check the stored revision and unchanged runtime permissions.
- `hitl-card` the card shows `승인이 필요합니다` before the tool runs.
- `hitl-reject` `거부` → `거부 확인` → badge `거부됨`, no retry error, no artifact produced.
- `hitl-sidebar-clear` after the resumed run settles, the sidebar row's attention icon (`[data-moldy-run-attention="<cid>"]`) disappears without a reload.
- `hitl-approve` approve → tool runs → `weekly-report.docx` appears in the files panel.
- `hitl-inbox` approve from the inbox and verify both the approved and rejected records.

## How to get to it (user POV)

- Chat with an agent that has a skill attached; the model requests `execute_in_skill`.
- Approval inbox page for pending requests.

## Driving it with verify-moldy

Preconditions:

- Baseline run healthy, logged in.
- For `hitl-reject` and `hitl-inbox`, both local images from
  ["Images"](../../../../docs/e2e-coverage.md#images) prepared before `up.sh`. The journeys stop
  with the commands when the run was started without one. Without the sandbox image the approval
  card never appears.
- Seeded skill `docx-document` installed with `installDocumentSkill()` and attached to a
  scripted-model agent (`skill_ids`). It installs through `/api/skill-intakes` like the app does,
  and only when the inspection is complete.

- **Approval settings.** Run `node .agents/skills/verify-moldy/scripts/drive.mjs skill-approval-settings`. Open an agent’s Settings tab and save chat approval separately.
- **Trigger.** Ask the agent to draft the weekly report and get approval before running the document tool.
- **Card.** Text `승인이 필요합니다` is visible (≤30 s).
- **Reject.** Click button `거부` (exact, last) then `거부 확인` (last). `거부됨` is visible and
  `승인 응답을 전송하지 못했습니다. 다시 시도하세요.` is absent.
- **Side effect.** `GET /api/conversations/<cid>/runs/active` settles to idle and
  `GET /api/conversations/<cid>/artifacts` returns an empty list. Approval uses `examples/weekly-report.json` in English and
  `examples/weekly-report.ko.json` in Korean. Both produce `weekly-report.docx`.
- **Sidebar clears.** `[data-moldy-run-attention="<cid>"]` reaches count 0 within 15 s
  (observed ≈5 ms after idle); `sidebarSettledMs` is recorded in `result.json`.
- **Approval and history.** `node .agents/skills/verify-moldy/scripts/drive.mjs hitl-inbox`.
- **Rejection and sidebar.** `node .agents/skills/verify-moldy/scripts/drive.mjs hitl-reject`.

### Skill execution and payment consent

Use the Korean fixture, PostgreSQL 16, Docker and the same local packages as
`backend/tests/execution_contract/test_skill_sequence.py`. Export immutable local
image IDs in `TEST_DOCUMENT_ENGINE_IMAGE`, `TEST_STUDIO_IMAGE`, `TEST_HANGUL_IMAGE`,
`TEST_PRINT_IMAGE` and `TEST_DIAGRAM_IMAGE`. Set `TEST_DIAGRAM_PACKAGE` to the
diagram-design directory containing the three export and verification scripts.
Check that ports 3312 and 8312 are free. Run each journey separately, in order.
The rollout journey finishes with the old policy active.

```bash
w=.agents/skills/verify-moldy/scripts
VERIFY_SKILL_REPLAY=1 VERIFY_FRONTEND_PORT=3312 VERIFY_BACKEND_PORT=8312 bash "$w/up.sh"
# Use the RUN_ID printed by up.sh.
bash "$w/doctor.sh" "$RUN_ID"
node "$w/drive.mjs" skill-approval-replay --run "$RUN_ID"
node "$w/drive.mjs" skill-approval-workflow --run "$RUN_ID"
node "$w/drive.mjs" skill-approval-rollout --run "$RUN_ID"
bash "$w/down.sh" "$RUN_ID"
```

The opt-in launcher runs `tests.skill_replay` only in the isolated development
stack with the `moldy_abcd_b` database. It supplies scripted model replies,
installation verdicts and an image endpoint with local receipts. The app owns
the chat, approvals, workers, reservations, ledger, rendering and publication.
The test uses synthetic images and sends no paid requests. Keep the private
run directory, credentials, browser traces and raw logs out of Git.

- The replay uses the API and worker defaults with no company override. Supply
  only immutable engine IDs. Run `REPLAY_MODE=parallel` to verify two separate
  prices on mobile. The bulk button must stay disabled and nothing can be sent
  before final submission. Run rollout last as it switches back to legacy.
- Replay creates a fresh chat per case. Use e.g. `REPLAY_MODE=2,lost` on the
  drive command to repeat a subset. The zero-card case includes an explicit
  prior choice for two specific images. The scripted model waits eight seconds
  after preparation at step 03 to allow that click. A two-image card counts once. Compare
  request, path, plan, approval position, resumed run and published version in
  `result.json`. A repeated card after reload has the same key.
- The mobile cases require the file overlay to stay closed without help from
  the journey. Repeat with `REPLAY_MODE=0,2 REPLAY_PREVIEW=1` to open the file
  panel during preparation and the spreadsheet during individual approval.
  Follow the cost or approval notice back to the focused card.
  The user must still choose whether to approve.
- Workflow restarts both workers while a business approval is pending, reloads
  the run and compares the completed agent step and output after approval.
- Rollout preserves a pending legacy approval, checks comparison logs, enables
  document automation, simulates a lost image receipt, then disables image and
  document automation separately. It looks up the original receipt twice.
  One send and a single charge must survive the final switch to legacy.

#### Receipt lookup during rollback

Leave image consent off while reconciling an unknown payment. In the configured
backend environment, use `python -m app.services.skill_receipts TENANT_UUID ORG_UUID ITEM_UUID`
for the original item. This operator command only queries a receipt for an
existing dispatch. Repeating it after settlement returns the saved confirmation.
It cannot send another request or publish a file. If the provider is unavailable
or the receipt is still unknown, keep the reservation for reconciliation.
The production adapter requires a certified provider with a fixed upper bound,
idempotent submission and receipt lookup. The fixture is confined to verification.
Keep a compatible worker for existing plans. Restore the legacy policy for new
requests only after checking pending approvals, outstanding effects and charges.

## Gotchas

- The scripted model matches requests that mention tool use and approval.
- Approving runs the real document script in a container of the sandbox image, not on the host.
- A retry message after rejection is a regression (resume race), not flake.
- For ~150 ms while the resume run executes, the sidebar still shows the attention icon
  (stale `interrupted` list entry). A screenshot taken right after `거부됨` can catch it;
  only an icon that survives run idle is a bug.
