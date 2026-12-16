"""Tool connection card, stage 5, Room (5-A3): the requester's connection wait carries the
connection in the requirement format next to the fields it always had; other members and
the Room summary see no answer, and a card flag that is off reads the wait as before."""

from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL
from app.exceptions import AppError
from app.models.room_journal import RoomEvent
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_answer_source import read_room_answer_slot
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_timeline_assignments import project_item
from app.services.room_timeline_scope import timeline_scope
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_held_connection import NEWS_QUERY, NewsRun, _start_news_run
from tests.rooms.test_room_native_connection_support import CLIENT_SECRET
from tests.rooms.test_room_retry_versions import scene

__all__ = ["scene"]

EXISTING = {"kind", "attempt", "actions", "answerToken"}


async def _requester_row(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, object], str, NewsRun]:
    external = Mock(side_effect=AssertionError("Unapproved external news request"))
    monkeypatch.setattr("app.agent_runtime.room_news_connection.outbound_http_client", external)
    source = await _start_news_run(scene, client, test_app, monkeypatch, expire=True)
    scene = source.scene
    async with TestSession() as db:
        wait = (
            await db.scalars(
                select(RoomQuestionWait).where(RoomQuestionWait.run_id == source.run_id)
            )
        ).one()
        assert await project_room_statuses(db, scene.actor, scene.room.id) >= 1
        await db.commit()
    async with TestSession() as db:
        target = await timeline_scope(
            db,
            scene.actor,
            room_id=scene.room.id,
            assignment_id=source.assignment_id,
            authz=scene.authz,
        )
        event = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == scene.room.id,
                    RoomEvent.origin_kind == "wait",
                    RoomEvent.origin_id == wait.id,
                    RoomEvent.status == "pending",
                )
            )
        ).one()
        summary = await project_item(db, scene.actor, replace(target, assignment_id=None), event)
        assert summary is None or summary.answer is None
        row = await project_item(db, scene.actor, target, event)
        assert row is not None and row.answer is not None
        with pytest.raises((AppError, GateRejected)):
            await read_room_answer_slot(
                db,
                replace(scene.actor, user_id=uuid4()),
                room_id=scene.room.id,
                assignment_id=source.assignment_id,
                wait_id=wait.id,
                authz=scene.authz,
            )
        for private in (NEWS_QUERY, CLIENT_SECRET, str(source.credential_id), str(source.run_id)):
            assert private not in row.model_dump_json(by_alias=True)
    return row.answer.model_dump(by_alias=True), row.model_dump_json(by_alias=True), source


async def test_the_requesters_connection_wait_carries_the_requirement_with_its_old_fields(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    answer, _, source = await _requester_row(scene, client, test_app, monkeypatch)

    assert set(answer) == EXISTING | {"connection"}
    assert (answer["kind"], answer["attempt"], answer["actions"]) == (
        "connection",
        1,
        ["retry", "skip", "cancel"],
    )
    connection = answer["connection"]
    assert isinstance(connection, dict)
    assert connection["version"] == 1
    assert connection["phase"] == "in_run"
    assert connection["fixable_by"] == "me"
    assert connection["resource"] == {
        "type": "tool",
        "id": str(source.tool_id),
        "name": ROOM_NEWS_TOOL,
    }
    assert connection["tool_names"] == [ROOM_NEWS_TOOL]
    assert connection["connect"]["credential_id"] is None
    assert "subject_user_id" not in connection


async def test_with_the_card_flag_off_the_wait_reads_exactly_as_before(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    answer, row, _ = await _requester_row(scene, client, test_app, monkeypatch)

    assert set(answer) == EXISTING
    assert '"connection":{' not in row
