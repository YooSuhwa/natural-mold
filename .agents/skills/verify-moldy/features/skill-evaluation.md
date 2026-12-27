# Skill evaluation

A skill owner imports a package, selects examples, reviews the price and providers, and authorizes an isolated script run. The owner can reopen a run, inspect its evidence, give feedback, cancel work and keep edits across version conflicts.

## Sub-features

- **Execution** uses cases 3 and 8, zero-based indexes 2 and 7. Switch the runner to the fallback and back to the primary model before requesting a quote. Changing just the grader requires a new quote and three fresh consent checks. The journey compares the selected roles with the quoted models and the local model requests. The first reply waits until the browser reloads and confirms the same run is still active.
- **Results** include four trials, masked records, per-case feedback, model usage and a comparison based on valid pairs. Case 3 produces a CSV in the sandbox with the skill. Without the skill, the model reads only the input CSV. Case 8 fails in both groups. The model with the skill reads its guide but never runs the script.
- **Cancellation** starts an agent evaluation and an answer evaluation, waits for their separate model requests, then cancels each from the corresponding view. The Korean journey cancels the answer evaluation first. The English journey cancels the agent evaluation first. In each case the other evaluation must remain active, with its cancel action available. The first completed run and its feedback survive.
- **Editing** covers input validation, typing during a pending save, retrying a failed list refresh while continuing to edit, two tabs editing one set, comparing versions and saving a draft after another tab hides the set. The language switcher changes how the same saved set and historical failures appear after reload.
- **Company settings** let a company admin allow or stop skill execution evaluations independently of the existing intake policy. Saving the setting grants no consent for individual runs.

## How to get to it (user POV)

Go to Skills, upload a ZIP, review the inspection, install it and open its Evaluation tab. Choose Run the skill, pick cases and models, review the estimate and confirm each consent. Open a trial record, leave feedback or use the current evaluation's cancel action. To compare drafts, edit the same set in two tabs and save in one tab before the other.

## Driving it with verify-moldy

Prepare the [skill inspector](../../../../docs/e2e-coverage.md#images), Docker, PostgreSQL 16, Chromium and the regular verify-moldy dependencies. From the repository root run either command, or omit the final argument to run both in order.

```bash
bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh skill-evaluation
E2E_FIXTURE_LOCALE=en bash .agents/skills/verify-moldy/scripts/skill-evaluation.sh skill-evaluation-edit
```

The wrapper starts a disposable OpenSandbox service, then starts and checks the app, drives Chromium and tears down the stack. Each journey installs its own synthetic package through the UI. The run directory retains screenshots, ARIA snapshots and results under `.verify-moldy/runs/<RUN_ID>/evidence/`. Inspect the screenshots and console log. Keep traces and the state file private.

Open the records for case 3 with the skill (`trial-record`), case 3 without it (`without-skill-record`) and case 8 with it (`failed-record`). Compare the two failures with their API details. Both have zero commands, no output files and a missing-file reason. The script check is inapplicable without the skill and fails when the skill is available.

While an answer evaluation is being graded, open the archive in a second tab. Cancel the answer evaluation in the first tab. Check that the second tab changes from grading to cancelled without a reload (`archive-grading`, `archive-cancelled`). The archive stays open. Return to the active sets and verify the cancelled run in the history.

Select the earlier completed skill run. Switch languages, reload the page, then switch back and reload again. The selected history entry, run ID and feedback must survive each change without another click on the run (`restored-history`, `translated-history`). The header continues to show the latest answer evaluation as cancelled.

### Company policy

Open Company settings, then Guardrails. Find Skill execution evaluations. Change the switch and save.
Use a fresh regular verify-moldy stack for this journey. It needs no sandbox or model because it only exercises the company setting.

```bash
node .agents/skills/verify-moldy/scripts/drive.mjs skill-evaluation-policy --run "$RUN_ID"
```

The journey requires a fresh default setting. It checks the switch with keyboard and pointer input, reloads after each save, and verifies the two revisions and unchanged intake configuration. It captures light and dark themes from 320px to 1440px. Use a separate run for each language.

## Gotchas

- The normal verification stack has evaluations switched off. This wrapper requires its own cluster, randomized credentials, local inspector and loopback OpenSandbox service. Explicitly disabling evaluation or sandbox execution stops the wrapper.
- Only the model HTTP transports are replaced in the isolated test processes. The grader alone receives the synthetic expected-answer marker. Recorded calls expose the model, role and flags without prompt contents. Prices and usage are synthetic.
- The editor journey holds a row lock in the disposable PostgreSQL cluster until the API reaches the save. Chromium temporarily goes offline for new requests. The save returns 201 while the next list request fails with ERR_INTERNET_DISCONNECTED. A separate short table lock delays the read-only retry so the tester can change the draft. Closing each lock connection rolls its transaction back.
- The editor also expects a 422 for an oversized input and two 412 responses for genuine stale updates. Inspect these steps in the console log. Unexpected exceptions or server errors fail the journey.
- Two synthetic past answer failures are added only to the new disposable set. Both English and Korean views must translate the timeout and safely display the unfamiliar value. The history and details must agree while the saved codes stay unchanged.
