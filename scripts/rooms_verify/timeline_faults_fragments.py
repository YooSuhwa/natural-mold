"""Observe a real running worker's checked text in the requester's assignment detail."""

# ruff: noqa: S101 -- assertions are the acceptance contract for this standalone probe.
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.conversation_gate import ConversationGateConfig
from room_http import checked
from sqlalchemy import select
from sqlalchemy import text as sql
from timeline_client import Observation, observe, post
from timeline_faults_membership import _applied, _marker, _snapshot
from timeline_faults_private import _record_result_state
from timeline_policy_config import company_policies

if TYPE_CHECKING:
    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


PROGRESS = "moldy.room.progress"


def _is_progress(frame: dict[str, Any]) -> bool:
    return frame.get("type") == "ACTIVITY_SNAPSHOT" and frame.get("activityType") == PROGRESS


@dataclass(frozen=True)
class Prefix:
    id: UUID
    version: int
    text: str

    @classmethod
    def parse(cls, entry: dict, assignment: UUID, expected: str) -> Prefix:
        if set(entry) != {"v", "id", "assignmentId", "version", "text"}:
            raise AssertionError("The detail preview includes undeclared fields")
        assert entry["v"] == 1
        assert entry["assignmentId"] == str(assignment)
        assert type(entry["version"]) is int
        assert entry["version"] > 0
        text = entry["text"]
        assert isinstance(text, str)
        assert text
        assert expected.startswith(text), "The streamed prefix differs from the checked final text"
        return cls(UUID(entry["id"]), entry["version"], text)

    def extends(self, prior: Prefix) -> bool:
        return (
            self.id == prior.id
            and self.version > prior.version
            and self.text != prior.text
            and self.text.startswith(prior.text)
        )


@asynccontextmanager
async def _detail(
    client: httpx.AsyncClient, fx: WorkFixture, assignment: UUID, cursor: str, output: Path
) -> AsyncIterator[Observation]:
    path = f"/api/rooms/{fx.room_id}/assignments/{assignment}/ag-ui"
    async with client.stream("GET", path, params={"after": cursor}, timeout=None) as response:
        if response.status_code != 200:
            raise AssertionError(f"Assignment detail returned HTTP {response.status_code}")
        stream = Observation(response, fx.room_id)
        first = await stream.read_until(lambda _: True)
        assert first["type"] == "RUN_STARTED"
        assert first["threadId"] == str(fx.room_id)
        try:
            yield stream
        except Exception:
            diagnostics = output / "progress-failure"
            diagnostics.mkdir(exist_ok=True)
            await _record_result_state(fx, assignment, diagnostics)
            raise


async def _next_prefix(stream: Observation, assignment: UUID, expected: str) -> tuple[Prefix, str]:
    frame = await stream.read_until(
        lambda f: _is_progress(f) or f["type"] in {"RUN_ERROR", "RUN_FINISHED"}, 35
    )
    if not _is_progress(frame):
        raise AssertionError("The detail observation ended before an approved progress frame")
    prefix = Prefix.parse(frame["content"], assignment, expected)
    assert frame["messageId"] == str(prefix.id)
    after = await stream.read_until(lambda _: True)
    assert after.get("name") == "moldy.room.cursor"
    assert after["value"]["assignmentId"] == str(assignment)
    assert stream.cursor
    return prefix, stream.cursor


async def _run(fx: WorkFixture, assignment: UUID) -> tuple[str, str, UUID, UUID]:
    async with fx.db() as db:
        row = (
            await db.execute(
                select(
                    RoomAssignment.status,
                    ConversationRun.status,
                    ConversationRun.id,
                    ConversationRun.conversation_id,
                )
                .select_from(RoomAssignment)
                .join(RoomAssignmentRun, RoomAssignmentRun.assignment_id == RoomAssignment.id)
                .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                .where(RoomAssignment.room_id == fx.room_id, RoomAssignment.id == assignment)
            )
        ).one()
        return row[0], row[1], row[2], row[3]


def _coarse(data: object, forbidden: tuple[str, ...]) -> None:
    wire = json.dumps(data, ensure_ascii=False)
    if any(secret in wire for secret in (PROGRESS, *forbidden)):
        raise AssertionError("A Room summary contained requester-only progress or execution data")


def _check_summary(
    frames: list[dict], *, result_id: str, expected: str, hidden_ids: tuple[str, ...], prefix: str
) -> None:
    _coarse(frames, hidden_ids)
    pending = False
    for frame in frames:
        if frame.get("name") == "moldy.room.cursor":
            assert pending, "A private progress change advanced a summary cursor"
            pending = False
        elif frame["type"] != "RUN_STARTED":
            pending = True
        if prefix not in json.dumps(frame, ensure_ascii=False):
            continue
        # A room-safe fixed agent's checked final may be public to both readers.
        if frame.get("name") == "moldy.room.item":
            item = frame["value"]["item"]
            assert (item["id"], item["body"]) == (result_id, expected)
        elif frame.get("name") == "moldy.room.message":
            message = frame["value"]["message"]
            assert (message["id"], message["body"]) == (result_id, expected)
        else:
            assert (frame["type"], frame.get("messageId"), frame.get("delta")) == (
                "TEXT_MESSAGE_CONTENT",
                result_id,
                expected,
            ), "A Room summary carried a partial execution body"


async def _durable_versions(
    fx: WorkFixture, assignment: UUID, physical: UUID, revisions: list[Prefix]
) -> int:
    async with fx.db() as db:
        records = (
            await db.execute(
                sql("""
            SELECT e.object_version, e.origin_id, e.audience, e.recipient_user_id,
                   s.run_id, s.ordinal, s.frame
              FROM room_events e
              LEFT JOIN room_progress_sources s
                ON s.progress_id=e.origin_id AND s.object_version=e.object_version
               AND s.ordinal=e.ordinal AND s.frame=e.frame
             WHERE e.room_id=:room AND e.assignment_id=:assignment
               AND e.kind='progress.updated' AND e.origin_kind='progress'
             ORDER BY e.seq
        """),
                {"room": fx.room_id, "assignment": assignment},
            )
        ).all()
    versions = [r.object_version for r in records]
    assert versions == sorted(set(versions)), "The worker journal repeated a progress revision"
    assert {v.version for v in revisions} <= set(versions)
    assert all(
        (r.origin_id, r.audience, r.recipient_user_id, r.run_id)
        == (revisions[0].id, "requester", fx.requester_id, physical)
        for r in records
    ), "Approved progress must identify exactly one private source and recipient"
    assert len({(r.ordinal, r.frame) for r in records}) == len(records)
    return len(versions)


async def verify_fragments(fx: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    from app.agent_runtime.e2e_room_progress_script import (
        ROOM_PROGRESS_EMAIL,
        ROOM_PROGRESS_EXPECTED,
        ROOM_PROGRESS_MARKER,
    )

    expected = ROOM_PROGRESS_EXPECTED
    config = ConversationGateConfig(
        web_mode="enforce",
        required_detector="common",
        prohibit_original=False,
        on_detection="redact",
        output_hold="progressive",
    )
    peer = replace(fx, api_base=stack.api_bases[1])
    async with (
        company_policies(fx) as policies,
        fx.client("requester") as requester,
        peer.client("requester") as requester_b,
        peer.client("manager") as manager,
    ):
        await policies.save(config)
        a, b = await asyncio.gather(
            _snapshot(requester, fx.room_id), _snapshot(manager, fx.room_id)
        )
        async with (
            observe(requester, fx.room_id, after=a["cursor"]) as own_summary,
            observe(manager, fx.room_id, after=b["cursor"]) as other_summary,
        ):
            receipt = await post(
                requester, fx.room_id, ROOM_PROGRESS_MARKER, recipient_ids=(fx.agent_a,)
            )
            [assignment_id] = receipt["assignmentIds"]
            assignment = UUID(assignment_id)
            detail_path = f"/api/rooms/{fx.room_id}/assignments/{assignment}/snapshot"
            initial = (await checked(requester, "GET", detail_path, 200)).json()
            await checked(manager, "GET", detail_path, 404)
            async with manager.stream(
                "GET", detail_path.removesuffix("/snapshot") + "/ag-ui"
            ) as denied:
                assert denied.status_code == 404

            revisions = []
            async with _detail(requester, fx, assignment, initial["cursor"], output) as first:
                while len(revisions) < 2:
                    update, cursor = await _next_prefix(first, assignment, expected)
                    if revisions:
                        assert update.extends(revisions[-1])
                    revisions.append(update)

            async with _detail(requester_b, fx, assignment, cursor, output) as resumed:
                while len(revisions) < 6:
                    update, _ = await _next_prefix(resumed, assignment, expected)
                    assert update.extends(revisions[-1]), (
                        "Repeated or reordered a previously applied prefix"
                    )
                    revisions.append(update)
                assignment_state, run_state, physical, conversation = await _run(fx, assignment)
                assert assignment_state == run_state == "running", (
                    "Expected six live revisions before completion"
                )
                active, own, other = await asyncio.gather(
                    checked(requester_b, "GET", detail_path, 200),
                    _snapshot(requester, fx.room_id),
                    _snapshot(manager, fx.room_id),
                )
                [visible] = active.json()["progress"]
                current = Prefix.parse(visible, assignment, expected)
                assert current == revisions[-1] or current.extends(revisions[-1])
                assert own["progress"] == other["progress"] == []
                hidden = (str(current.id), str(physical), str(conversation), revisions[0].text)
                _coarse(own, hidden)
                _coarse(other, hidden)
                for snapshot in (own, other):
                    [card] = [
                        item for item in snapshot["assignments"] if item["id"] == assignment_id
                    ]
                    assert card["status"] == "running"
                running_barrier = _marker("실행 중 공개 확인")
                await post(requester, fx.room_id, running_barrier)
                await asyncio.gather(
                    _applied(own_summary, running_barrier), _applied(other_summary, running_barrier)
                )
                _coarse(own_summary.received, hidden)
                _coarse(other_summary.received, hidden)

                remaining = len(resumed.received)
                final = await resumed.read_until(
                    lambda f: (
                        f.get("name") == "moldy.room.item"
                        and f["value"]["item"].get("kind") == "result"
                    ),
                    60,
                )
                assert final["value"]["item"].get("body") == expected
                assert final["value"]["item"].get("assignmentId") == assignment_id
                await resumed.read_until(lambda f: f.get("name") == "moldy.room.cursor")
                for frame in resumed.received[remaining:]:
                    if _is_progress(frame):
                        prefix = Prefix.parse(frame["content"], assignment, expected)
                        assert prefix.extends(revisions[-1])
                        revisions.append(prefix)

            done = (await checked(requester_b, "GET", detail_path, 200)).json()
            assert done["progress"] == []
            terminal = await _run(fx, assignment)
            assert terminal == ("completed", "completed", physical, conversation)
            journal_count = await _durable_versions(fx, assignment, physical, revisions)
            barrier = _marker("상세 종료 확인")
            await post(requester, fx.room_id, barrier)
            await asyncio.gather(_applied(own_summary, barrier), _applied(other_summary, barrier))
            for summary in (own_summary, other_summary):
                _check_summary(
                    summary.received,
                    result_id=final["value"]["item"]["id"],
                    expected=expected,
                    hidden_ids=hidden[:-1],
                    prefix=revisions[0].text,
                )
            transcript = [
                first.received,
                resumed.received,
                own_summary.received,
                other_summary.received,
            ]
            wire = json.dumps(transcript, ensure_ascii=False)
            assert all(
                token not in wire
                for token in (
                    ROOM_PROGRESS_EMAIL.partition("@")[0],
                    str(physical),
                    str(conversation),
                )
            )
            verified = await stack.verify_transcripts(transcript)

    result = {
        "separate_replicas": 2,
        "applied_progress_versions": len(revisions),
        "running_progress_versions_observed": 6,
        "room_summary_progress_frames": 0,
        "running_detail_snapshot_matches": True,
        "terminal_preview_count": 0,
        "verified_sdk_observations": verified,
        "physical_runs": 1,
        "durable_private_progress_revisions": journal_count,
    }
    (output / "progress-fragments.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
