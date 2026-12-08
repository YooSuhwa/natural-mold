---
name: verify-trigger-admission
description: Recheck worker admission when scheduler fingerprints, job identity or PostgreSQL enqueue transactions change.
---

A reconciled one-time date must enqueue one job. Scheduling the same trigger for a new date must enqueue another. Duplicate admission can run a trigger's external actions twice.

From `backend/` run `uv run pytest -qs tests/test_trigger_admission_model.py`. With three callbacks for one trigger (A, A, B), the model explores every enabled ordering of lookup, unique insert and commit. Its keys come from jobs written by the actual scheduler callback. With PostgreSQL READ COMMITTED, a conflicting insert waits for the uncommitted writer and can read the winner after it commits. From the repo root run `bash scripts/run-isolated-postgres-tests.sh all --manifest .omo/evidence/project-restart-consolidated-roadmap/trigger-admission.json` to check this assumption against PostgreSQL.

Coverage was checked at `895e82bf7`. Trace the persisted arguments in `backend/app/scheduler.py` (add_trigger_job, execute_scheduled_trigger), scheduled_request and hand_firing_to_workers in `backend/app/conversation_runs/triggers.py`, enqueue in `backend/app/jobs/service.py`, and uq_jobs_idempotency in `backend/app/models/job.py`. The model assumes one tenant, one job type, successful commits and enabled workers. Leadership changes, process crashes, local execution, time-zone normalization and downstream side effects are outside its bounds.

To reproduce the historical failure, export the backend from `617618337^` with git archive into a temporary directory, copy in tests/test_trigger_admission_model.py, and run it there using the same Python 3.12 test environment. Two commits of date A produce two rows. A scratch change that substitutes a constant occurrence for all dates must instead fail with a lost date. Restore the code and rerun both checks. On a new trace, compare each step to the transaction and unique constraint before changing the model. Update the sync commit after verifying that correspondence.
