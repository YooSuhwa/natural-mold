"""R19: edit a live two-target post and explicitly reissue just one immutable input."""

# ruff: noqa: S101 -- these assertions define the acceptance gate.
from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.conversation_runs.site import ROOM_TEXT_CONTROL_JOB
from timeline_policy_commands import Command, accepted, require_status
from timeline_policy_storage import _snapshot
from timeline_policy_worker import observed
from timeline_retry_observer import HOLD, PROBE_EMAILS, PROBE_MARKERS

if TYPE_CHECKING:
    from psycopg.rows import DictRow
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


def _attempts(fx: WorkFixture, message: UUID) -> list[DictRow]:
    with _snapshot(fx) as db:
        return list(
            db.execute(
                """SELECT q.id AS root, q.input_version AS root_version, q.run_count,
                      a.id, a.task_id, a.agent_id, a.attempt_no, a.is_current, a.status,
                      a.input_message_id, a.input_version, d.input_id, i.input_payload,
                      i.admission_detector_version AS detector,
                      i.admission_inspection_status AS inspection,
                      l.run_id, r.status AS run_status, r.worker_instance_id,
                      r.metadata_json->'room_control_version' AS control_version,
                      j.state AS job_status, j.type AS job_type, j.attempts, z.id AS result_id
               FROM room_requests q JOIN room_assignments a ON a.request_id=q.id
               LEFT JOIN room_deliveries d ON d.assignment_id=a.id
               LEFT JOIN conversation_run_inputs i ON i.id=d.input_id
               LEFT JOIN room_assignment_runs l ON l.assignment_id=a.id
               LEFT JOIN conversation_runs r ON r.id=l.run_id
               LEFT JOIN jobs j ON j.resource_id=r.id::text AND j.type LIKE 'conversation.%%'
               LEFT JOIN room_assignment_results z ON z.run_id=r.id
               WHERE q.room_id=%s AND q.message_id=%s ORDER BY a.agent_id, a.attempt_no""",
                (fx.room_id, message),
            )
        )


def _source(fx: WorkFixture, message: UUID) -> tuple[list[int], int]:
    with _snapshot(fx) as db:
        versions = list(
            db.execute(
                """SELECT v.version,v.body,v.detector_version,m.body AS original,m.current_version
               FROM room_message_versions v JOIN room_messages m ON m.id=v.message_id
               WHERE m.room_id=%s AND m.id=%s ORDER BY v.version""",
                (fx.room_id, message),
            )
        )
        assert [r["version"] for r in versions] == list(range(1, len(versions) + 1))
        assert all(r["current_version"] == len(versions) for r in versions)
        for row in versions:
            assert PROBE_MARKERS[0] in row["original"]
            assert not any(tag in row["original"] for tag in PROBE_MARKERS[1:])
            assert PROBE_MARKERS[row["version"] - 1] in row["body"]
            assert "[이메일]" in row["body"]
            assert not any(raw in row["body"] or raw in row["original"] for raw in PROBE_EMAILS)
            assert "schift-v7-9d9bc145" in row["detector_version"]
        commands = list(
            db.execute("SELECT id FROM room_work_commands WHERE room_id=%s", (fx.room_id,))
        )
        return [r["version"] for r in versions], len(commands)


async def _active(fx: WorkFixture, message: UUID, directory: Path) -> DictRow:
    async with asyncio.timeout(150):
        while True:
            runs = {
                entry["run"]
                for entry in observed(directory)
                if entry["kind"] == "r19_model_input" and entry["count"] == 1
            }
            rows = await asyncio.to_thread(_attempts, fx, message)
            assert len(rows) == 2
            assert all(r["input_version"] == 1 for r in rows)
            for row in rows:
                if str(row["run_id"]) in runs:
                    assert row["status"] == row["run_status"] == "running"
                    assert row["is_current"]
                    return row
                assert row["status"] not in {"failed", "canceled", "rejected"}, (
                    "Initial attempt failed"
                )
            await asyncio.sleep(0.15)
    raise AssertionError("Did not observe the running original model invocation")


async def _settled(fx: WorkFixture, message: UUID) -> list[DictRow]:
    async with asyncio.timeout(160):
        while True:
            rows = await asyncio.to_thread(_attempts, fx, message)
            assert len(rows) <= 3, "The retry created extra attempts"
            assert not any(
                row["status"] in {"failed", "rejected", "canceled"}
                or row["run_status"] in {"failed", "stale", "canceled"}
                for row in rows
            ), "A protected attempt failed or the worker created duplicate effects"
            if len(rows) == 3 and all(
                row["status"] == row["run_status"] == "completed"
                and row["job_status"] == "succeeded"
                and row["result_id"]
                for row in rows
            ):
                return rows
            await asyncio.sleep(0.2)
    raise AssertionError("Deferred retry did not complete")


def _effects(rows: list[DictRow], original: DictRow, message: UUID, directory: Path) -> None:
    selected = [r for r in rows if r["task_id"] == original["task_id"]]
    untouched = [r for r in rows if r["task_id"] != original["task_id"]]
    assert len({r["root"] for r in rows}) == 1
    assert len({r["task_id"] for r in rows}) == 2
    assert all(r["root_version"] == 1 and r["run_count"] == 3 for r in rows)
    assert [r["input_version"] for r in selected] == [1, 2]
    assert [r["is_current"] for r in selected] == [False, True]
    assert selected[0]["id"] == original["id"]
    assert selected[0]["run_id"] == original["run_id"]
    assert selected[0]["agent_id"] == selected[1]["agent_id"]
    assert [(r["attempt_no"], r["input_version"], r["is_current"]) for r in untouched] == [
        (1, 1, True)
    ]
    assert len({r["run_id"] for r in rows}) == len({r["input_id"] for r in rows}) == 3
    entries = observed(directory)
    assert not any(e["kind"] in {"r19_invalid_input", "r19_barrier_timeout"} for e in entries)
    for row in rows:
        version = row["input_version"]
        assert row["input_message_id"] == message
        assert row["job_type"] == ROOM_TEXT_CONTROL_JOB
        assert type(row["control_version"]) is int
        assert row["control_version"] == 5
        assert row["worker_instance_id"]
        assert row["attempts"] == 1
        assert row["inspection"] == "complete"
        assert "schift-v7-9d9bc145" in row["detector"]
        payload = str(row["input_payload"])
        assert PROBE_MARKERS[version - 1] in payload
        assert not any(tag in payload for v, tag in enumerate(PROBE_MARKERS, 1) if v != version)
        assert "[이메일]" in payload
        assert not any(raw in payload for raw in PROBE_EMAILS)
        versions = {
            e["count"]
            for e in entries
            if e["run"] == str(row["run_id"]) and e["kind"] == "r19_model_input"
        }
        assert versions == {version}, "Provider input mismatches the immutable assignment version"


async def verify_retry(fixture: WorkFixture, stack: TimelineStack) -> dict[str, Any]:
    fx = await fixture.sibling_room()
    replica = replace(fx, api_base=stack.api_bases[1])
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    texts = [f"{tag}. 문의 {raw}" for tag, raw in zip(PROBE_MARKERS, PROBE_EMAILS, strict=True)]
    direct = Command(
        fx.room_id,
        uuid4(),
        {
            "operation": "room_post",
            "text": texts[0],
            "audience": "room",
            "recipientIds": [{"kind": "agent", "id": str(a)} for a in (fx.agent_a, fx.agent_b)],
        },
    )
    async with (
        fx.client() as writer,
        replica.client() as reader,
        fx.client("manager") as manager,
    ):
        flag = directory / HOLD
        flag.touch(mode=0o600, exist_ok=False)
        try:
            posted = await accepted(direct, writer)
            message = UUID(posted["messageId"])
            old = await _active(fx, message, directory)
            edit = Command(
                fx.room_id,
                uuid4(),
                {
                    "operation": "room_edit",
                    "messageId": str(message),
                    "expectedVersion": 1,
                    "text": texts[1],
                },
            )
            assert (await accepted(edit, writer))["messageVersion"] == 2
            assert await asyncio.to_thread(_source, fx, message) == ([1, 2], 0)
            rows = await asyncio.to_thread(_attempts, fx, message)
            assert len(rows) == 2
            assert all(r["input_version"] == 1 and r["is_current"] for r in rows)
            retry = Command(
                fx.room_id,
                uuid4(),
                {
                    "operation": "room_retry",
                    "assignmentId": str(old["id"]),
                    "messageId": str(message),
                    "expectedVersion": 2,
                },
            )
            require_status(await retry.send(manager), 404)
            stale = replace(
                retry, request_id=uuid4(), fields={**retry.fields, "expectedVersion": 1}
            )
            require_status(await stale.send(writer), 409)
            receipt, parallel_replay = await asyncio.gather(
                accepted(retry, writer), accepted(retry, reader)
            )
            assert receipt["workStatus"] == "waiting"
            assert receipt["assignmentId"] == str(old["id"])
            assert receipt == parallel_replay
            competitor = replace(retry, request_id=uuid4())
            require_status(await competitor.send(reader), 409)
            later = replace(
                edit,
                request_id=uuid4(),
                fields={**edit.fields, "expectedVersion": 2, "text": texts[2]},
            )
            assert (await accepted(later, writer))["messageVersion"] == 3
            assert await asyncio.to_thread(_source, fx, message) == ([1, 2, 3], 1)
            rows = await asyncio.to_thread(_attempts, fx, message)
            assert len(rows) == 2
            assert next(r["run_status"] for r in rows if r["id"] == old["id"]) == "running"
        finally:
            flag.unlink(missing_ok=True)
        rows = await _settled(fx, message)
        _effects(rows, old, message, directory)
        assert receipt == await accepted(retry, reader)
        assert await asyncio.to_thread(_source, fx, message) == ([1, 2, 3], 1)
        assert len(await asyncio.to_thread(_attempts, fx, message)) == 3
    return {
        "policy": "enforce_redact_schift",
        "targets": 2,
        "requests": 1,
        "physical_worker_runs": 3,
        "physical_job_type": ROOM_TEXT_CONTROL_JOB,
        "physical_control_versions": [row["control_version"] for row in rows],
        "new_attempts_on_edit": 0,
        "explicit_successors": 1,
        "selected_input_versions": [1, 2],
        "other_input_versions": [1],
        "latest_unrequested_version": 3,
        "protected_worker_inputs_verified": 3,
        "same_receipt_replays": 2,
        "second_pending_command_status": 409,
        "manager_retry_status": 404,
        "stale_retry_status": 409,
    }
