"""Exercise actual worker recovery, checkpoint persistence, billing and per-call authorization."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.

from __future__ import annotations

import asyncio
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from room_http import checked
from sqlalchemy import func, select, text
from work_runtime_observer import observations_for

from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.models.token_usage import TokenUsage
from app.services.room_usage import room_spend

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def wait_run(
    fixture: WorkFixture, request_id: UUID, *, wait_seconds: int = 100
) -> tuple[UUID, UUID, str]:
    """Wait for a single target's committed physical run to finish."""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        async with fixture.db() as db:
            run = (
                await db.execute(
                    select(
                        ConversationRun.id,
                        ConversationRun.conversation_id,
                        ConversationRun.status,
                        RoomAssignment.status.label("assignment_status"),
                    )
                    .select_from(RoomAssignment)
                    .outerjoin(
                        RoomAssignmentRun,
                        RoomAssignmentRun.assignment_id == RoomAssignment.id,
                    )
                    .outerjoin(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                    .where(RoomAssignment.request_id == request_id)
                )
            ).one_or_none()
        if run is not None and run.status in RUN_TERMINAL_STATUSES:
            return run.id, run.conversation_id, run.status
        if (
            run is not None
            and run.id is None
            and run.assignment_status in {"completed", "failed", "canceled", "rejected"}
        ):
            raise AssertionError(
                f"Assignment ended as {run.assignment_status} without a physical run"
            )
        await asyncio.sleep(0.2)
    async with fixture.db() as db:
        states = (
            await db.execute(
                select(
                    RoomAssignment.status,
                    RoomDelivery.status,
                    ConversationRunInput.status,
                )
                .join(RoomDelivery, RoomDelivery.assignment_id == RoomAssignment.id)
                .outerjoin(
                    ConversationRunInput,
                    ConversationRunInput.id == RoomDelivery.input_id,
                )
                .where(RoomAssignment.request_id == request_id)
            )
        ).all()
    raise AssertionError(
        f"No terminal room run in {wait_seconds}s. Assignment/delivery/input: {states}"
    )


async def _submit(fx: WorkFixture, agent: UUID, marker: str) -> UUID:
    await fx.configure_script(agent, marker)
    message = await fx.approved(agent_ids=[agent])
    request = await fx.admit(message, [agent])
    return request.id


async def _charge(
    fx: WorkFixture, root: UUID, agent: UUID, *, expected_subject: UUID, attempts: int
) -> dict:
    run, conversation, status = await wait_run(fx, root)
    if status != "completed":
        async with fx.db() as db:
            code = await db.scalar(
                select(ConversationRun.error_code).where(ConversationRun.id == run)
            )
        raise AssertionError(f"Room run ended as {status} ({code})")
    job_query = select(Job).where(Job.resource_id == str(run))
    if attempts:
        # The run is committed before the job's next poll records its final state.
        async with asyncio.timeout(15):
            while True:
                async with fx.db() as db:
                    job = (await db.scalars(job_query)).one()
                if job.state == "succeeded":
                    break
                await asyncio.sleep(0.2)
        assert (job.attempts, job.actor_id) == (attempts, fx.requester_id)
        assert job.type == "conversation.room.run@v1"
        assert job.result == {"status": "completed"}
        assert job.idempotency_key == job.resource_id == str(run)
    else:
        async with fx.db() as db:
            job = (await db.scalars(job_query)).one_or_none()
        assert job is None, "A room accepted without a compatible worker created a worker job"
    async with fx.db() as db:
        binding = (
            await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.request_id == root))
        ).one()
        turns = (
            await db.execute(
                select(
                    Conversation.source,
                    ConversationRun.source,
                    ConversationRun.run_source,
                    ConversationRunInput.source,
                    ConversationRun.user_id,
                    ConversationRun.agent_id,
                )
                .select_from(Conversation)
                .join(ConversationRun, ConversationRun.conversation_id == Conversation.id)
                .join(
                    ConversationRunInput,
                    ConversationRunInput.run_id == ConversationRun.id,
                )
                .where(Conversation.id == conversation)
            )
        ).one()
        assert tuple(turns) == ("room", "chat", "CHAT", "chat", fx.requester_id, agent)
        assert binding.input_id is not None
        if job is not None:
            assert job.payload["input_id"] == str(binding.input_id)
        rows = list(await db.scalars(select(TokenUsage).where(TokenUsage.room_request_id == root)))
        assert len(rows) == 1
        charge = rows[0]
        assert (charge.run_id, charge.room_id, charge.room_assignment_id) == (
            run,
            fx.room_id,
            binding.assignment_id,
        )
        assert (
            charge.agent_id,
            charge.caller_user_id,
            charge.resource_owner_user_id,
            charge.credential_subject_user_id,
        ) == (agent, fx.requester_id, fx.manager_id, expected_subject)
        assert (
            charge.prompt_tokens,
            charge.completion_tokens,
            charge.total_tokens,
        ) == (30, 12, 42)
        # These are the positive test prices configured on the isolated scripted model.
        assert charge.estimated_cost == Decimal("0.00054")
        spent = await room_spend(db, room_id=fx.room_id, request_id=root)
        assert (
            spent.priced_usd,
            spent.total_tokens,
            spent.unpriced_count,
            spent.pending_count,
        ) == (charge.estimated_cost, charge.total_tokens, 0, 0)
        checkpoints = await db.scalar(
            text("SELECT count(*) FROM checkpoints WHERE thread_id=:thread"),
            {"thread": str(conversation)},
        )
        assert (checkpoints or 0) > 0, "Missing PostgreSQL graph checkpoints"
    return {
        "tokens": charge.total_tokens,
        "usd": str(charge.estimated_cost),
        "job_attempts": job.attempts if job is not None else 0,
        "checkpoints": checkpoints,
    }


async def _crash_and_recover(fx: WorkFixture, workers: WorkProcesses, directory: Path) -> dict:
    armed = directory / "hold-next-claimed-job"
    before = len(observations_for(directory, "held_claim"))
    armed.touch(exist_ok=False)
    try:
        root = await _submit(fx, fx.agent_a, "E2E_TOKEN_USAGE_STREAM_ROOMS_RUNTIME_CLAIM")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            held = observations_for(directory, "held_claim")[before:]
            if held:
                break
            await asyncio.sleep(0.1)
        assert len(held) == 1, "Worker did not enter the claimed input launch"
        record = held[0]
        async with fx.db() as db:
            bound = (
                await db.scalars(
                    select(RoomAssignmentRun).where(RoomAssignmentRun.request_id == root)
                )
            ).one()
            assert (str(bound.run_id), str(bound.input_id)) == (
                record["run_id"],
                record["input_id"],
            )
            claimed = (
                await db.scalars(select(Job).where(Job.resource_id == str(bound.run_id)))
            ).one()
            assert (claimed.state, claimed.attempts) == ("running", 1)
            assert claimed.type == "conversation.room.run@v1"
            assert claimed.locked_by
            assert f"-{record['pid']}-" in claimed.locked_by
            assert not observations_for(directory, "recovered"), (
                "First worker already called the model"
            )
        await workers.stop(kill=True)
        assert any(
            entry["pid"] == record["pid"] and entry.get("returncode") == -9
            for entry in workers.history
        )
    finally:
        armed.unlink(missing_ok=True)
    await workers.start_legacy_chat()
    legacy = workers.history[-1]
    assert "conversation.run" in legacy["heartbeat_types"]
    assert claimed.type not in legacy["heartbeat_types"]
    # Use the queue's actual database clock. The old claim must remain untouched
    # while a worker advertising only earlier chat job types is polling.
    async with asyncio.timeout(60):
        while True:
            async with fx.db() as db:
                expired = await db.scalar(
                    select(Job.lease_until < func.clock_timestamp()).where(Job.id == claimed.id)
                )
            if expired:
                break
            await asyncio.sleep(0.2)
    await asyncio.sleep(settings.jobs_poll_seconds * 2 + 0.5)
    async with fx.db() as db:
        still_held = await db.get_one(Job, claimed.id)
        assert (still_held.attempts, still_held.locked_by, still_held.state) == (
            1,
            claimed.locked_by,
            "running",
        )
        assert not await db.scalar(select(TokenUsage.id).where(TokenUsage.room_request_id == root))
    assert not observations_for(directory, "recovered"), "Legacy worker called the model"
    await workers.stop()
    await workers.start()
    bill = await _charge(fx, root, fx.agent_a, expected_subject=fx.manager_id, attempts=2)
    events = observations_for(directory, "recovered")
    assert {event["process"] for event in events} == {"app.jobs.worker"}
    pids = {event["pid"] for event in events}
    assert len(pids) == 1
    assert record["pid"] not in pids
    # _stream enters _generate for this fixture and produces one billed generation.
    assert sum(event["method"] == "_generate" for event in events) == 1
    return {
        "kill_signal": "SIGKILL",
        "claimed_pid": record["pid"],
        "expired_lease_legacy_worker_pid": legacy["pid"],
        "legacy_worker_job_types": legacy["heartbeat_types"],
        "recovery_pid": pids.pop(),
        **bill,
    }


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict[str, Any]:
    from work_prepared_receipts import verify as verify_prepared
    from work_runtime_memory import verify as verify_memory
    from work_runtime_turnover import verify as verify_turnover

    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    assert not any(entry["role"] == "worker" for entry in workers.history)
    root = await _submit(fixture, fixture.agent_b, "E2E_TOKEN_USAGE_STREAM_ROOMS_RUNTIME_FALLBACK")
    fallback = await _charge(
        fixture, root, fixture.agent_b, expected_subject=fixture.requester_id, attempts=0
    )
    fallback_calls = observations_for(directory, "fallback")
    assert sum(row["method"] == "_generate" for row in fallback_calls) == 1
    assert {row["process"] for row in fallback_calls} == {"uvicorn"}
    await workers.start()
    # The fixed and per-user agents have the same owner. Their caller and cost stay
    # identical while the credential subject must change with the selected agent.
    root = await _submit(fixture, fixture.agent_b, "E2E_TOKEN_USAGE_STREAM_ROOMS_RUNTIME_CONTROL")
    control = await _charge(
        fixture,
        root,
        fixture.agent_b,
        expected_subject=fixture.requester_id,
        attempts=1,
    )
    events = observations_for(directory, "control")
    assert sum(row["method"] == "_generate" for row in events) == 1
    assert {row["process"] for row in events} == {"app.jobs.worker"}
    recovered = await _crash_and_recover(fixture, workers, directory)
    async with (
        fixture.client() as requester,
        fixture.client("manager") as manager,
        fixture.client("outsider") as outsider,
    ):
        path = f"/api/rooms/{fixture.room_id}/usage"
        billed = (await checked(requester, "GET", path, 200)).json()
        owner = (await checked(manager, "GET", path, 200)).json()
        await checked(outsider, "GET", path, 404)
        assert billed["total_tokens"] == 126
        assert Decimal(str(billed["priced_usd"])) == Decimal("0.00162")
        assert billed["pending_count"] == billed["unpriced_count"] == 0
        assert owner["total_tokens"] == 0
        assert Decimal(str(owner["priced_usd"])) == 0
    return {
        "scripted_provider": "E2E LangChain provider, selected by a fixture agent system tag",
        "private_and_room_memory": await verify_memory(fixture, workers, directory),
        "per_call_authorization": await verify_turnover(fixture, workers, directory),
        "prepared_tool_receipts": await verify_prepared(fixture, workers),
        "api_fallback": fallback,
        "per_user_control": control,
        "fixed_agent_recovery": recovered,
        "requester_room_bill": billed,
        "agent_owner_room_bill": owner,
        "outsider_room_bill_http_status": 404,
    }
