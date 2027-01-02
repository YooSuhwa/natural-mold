"""Only the exact file selected for a Room assignment enters the transient model input."""

from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain.agents.middleware import ModelFallbackMiddleware, PIIMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_agent_builder import build_agent
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    recheck_room_execution,
    room_context_for_run,
)
from app.authz.runtime import get_authz
from app.config import settings
from app.conversation_gate import room_model_materials as materials
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.exceptions import NotFoundError
from app.guardrails.middleware import Guard
from app.guardrails.rules import Action, Rule, RuleSet, Stage
from app.models.conversation_run import ConversationRun
from app.models.room import RoomFileVersion
from app.models.room_file import RoomMessageFile
from app.models.room_journal import RoomMessageVersion
from app.models.room_work_execution import RoomDelivery
from app.services import conversation_run_queue_worker as worker
from app.services import room_file_objects
from app.services.prepared_run_state import mark_prepared_running
from app.services.room_file_publications import register_file, revoke_file
from app.services.room_work import admit_room_request
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import allow
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.management_api_fixture import ROOMS
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_metadata_commands import _input
from tests.test_conversation_gate_model import _config, _RecordingModel

type Selection = tuple[
    RoomExecutionContext, GatePolicy, list[RoomFileVersion], dict[UUID, bytes], list[UUID]
]


@pytest.fixture(autouse=True)
def room_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)


@pytest.fixture
async def selection(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> Selection:
    rows = await seed_unit_room_execution(db)
    room = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    scope = {"room_id": room.room_id, "org_id": room.org_id, "tenant_id": room.tenant_id}
    message_id = rows.request.message_id
    assert message_id is not None
    db.add(
        RoomMessageVersion(
            **scope, message_id=message_id, version=1, state="posted", body="Use file"
        )
    )
    logical_id = uuid4()
    files = [
        RoomFileVersion(
            **scope,
            file_id=logical_id,
            version=1,
            name="selected.txt",
            storage_key="test/one",
            media_type="text/plain",
            byte_size=3,
        ),
        RoomFileVersion(
            **scope,
            file_id=logical_id,
            version=2,
            name="newer.txt",
            storage_key="test/two",
            media_type="text/plain",
            byte_size=3,
        ),
    ]
    db.add_all(files)
    await db.flush()
    rows.assignment.input_message_id, rows.assignment.input_version = message_id, 1
    db.add(
        RoomMessageFile(
            **scope, message_id=message_id, message_version=1, file_version_id=files[0].id
        )
    )
    await db.flush()
    content = {
        files[0].id: b"Selected V1 material contains fixture@example.test.",
        files[1].id: b"unselected V2",
    }
    reads: list[UUID] = []

    async def read_file(
        session: AsyncSession, context: RoomExecutionContext, *, version_id: UUID
    ) -> tuple[str, bytes]:
        assert context == room
        reads.append(version_id)
        row = await session.get_one(RoomFileVersion, version_id)
        return row.name, content[version_id]

    monkeypatch.setattr(materials, "read_assignment_file", read_file)
    monkeypatch.setattr(materials, "tenant_session", lambda _room: nullcontext(db))
    monkeypatch.setattr(
        "app.conversation_gate.room_text.room_text_commands_available", lambda: True
    )
    return room, await read_room_publication_policy(db, room.tenant_id), files, content, reads


@pytest.mark.parametrize(("stage", "action"), [("input", "block"), ("llm_send", "redact")])
async def test_materials_inherit_agent_rules_without_checkpointing_source(
    selection: Selection, stage: Stage, action: Action
) -> None:
    room, policy, files, _, reads = selection
    guard = Guard(
        RuleSet(
            "material",
            1,
            (Rule("email", ("common",), frozenset([stage]), action, frozenset(["EMAIL"])),),
        ),
        room.tenant_id,
    )
    store = InMemorySaver()
    model = _RecordingModel(responses=[AIMessage(content="Done")])
    with chat_model_build(
        GatePolicy.from_snapshot(room.tenant_id, policy.to_snapshot()), room=room
    ):
        graph = build_agent(model, [], "Help", guard=guard, checkpointer=store)
    state = {"messages": [HumanMessage(id="question", content="Use the selected reference")]}
    if action == "block":
        with pytest.raises(GateRejected) as denied:
            await graph.ainvoke(state, _config())
        assert denied.value.reason == GateReason.POLICY_BLOCKED
        assert not model.seen
    else:
        await graph.ainvoke(state, _config())
        assert len(model.seen) == 1
        prompt = repr(model.seen[0])
        assert all(s in prompt for s in ("Selected V1 material", "selected.txt"))
        assert not any(
            s in prompt
            for s in (
                "fixture@example.test",
                "newer.txt",
                "unselected V2",
                str(files[0].id),
                str(room.conversation_id),
            )
        )
        assert model.seen[0][-1].content == "Use the selected reference"
    assert reads == [files[0].id]
    checkpoints = repr((store.blobs, store.storage, store.writes))
    assert all(
        s not in checkpoints
        for s in ("selected.txt", "Selected V1 material", "fixture@example.test")
    )


def _request(*asked: str, takes: int | None = 100_000) -> ModelRequest:
    model = _RecordingModel(responses=[])
    if takes:
        model.profile = {"max_input_tokens": takes}
    return ModelRequest(
        model=model, messages=[HumanMessage(content=ident, id=ident) for ident in asked]
    )


async def test_physical_retry_requires_live_version_and_matching_worker(
    db: AsyncSession, selection: Selection
) -> None:
    room, policy, (v1, _), content, reads = selection
    async with materials.room_materials(room, policy, _request()) as docs:
        assert "Selected V1 material" in str(docs)
        await materials.recheck_material_bytes(db, room)
        await recheck_room_execution(db, room)
        await acquire_execution_proof(db, room)
        await materials.recheck_locked_materials(db, room)
        v1.revoked_at = datetime.now(UTC)
        await db.flush()
        with pytest.raises(GateRejected):
            await materials.recheck_locked_materials(db, room)
        content[v1.id] = b"changed"
        with pytest.raises(GateRejected):
            await materials.recheck_material_bytes(db, room)
    assert reads == [v1.id] * 3
    with pytest.raises(GateRejected):
        await materials.recheck_locked_materials(db, room)


async def test_a_file_kept_from_an_earlier_turn_is_checked_again_at_each_send(
    db: AsyncSession, selection: Selection, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, (chosen, kept), content, _ = selection
    earlier = AsyncMock(return_value=[("asked before", frozenset([kept.id]))])
    monkeypatch.setattr(materials, "earlier_turn_files", earlier)
    for other in (_request("asked now"), _request("asked before", takes=None)):
        async with materials.room_materials(room, policy, other) as docs:
            assert [doc.question_id for doc in docs] == [None]
    async with materials.room_materials(room, policy, _request("asked before")) as docs:
        assert {doc.question_id: doc.selected for doc in docs} == {
            None: True,
            "asked before": False,
        }
        await recheck_room_execution(db, room)
        await acquire_execution_proof(db, room)
        await materials.recheck_material_bytes(db, room)
        await materials.recheck_locked_materials(db, room)
        kept.revoked_at = datetime.now(UTC)
        await db.flush()
        with pytest.raises(GateRejected):
            await materials.recheck_locked_materials(db, room)
        content[kept.id] = b"changed"
        with pytest.raises(GateRejected):
            await materials.recheck_material_bytes(db, room)
    assert chosen.revoked_at is None


async def test_existing_agent_pii_masks_material_input_with_company_filter_off(
    selection: Selection,
) -> None:
    room, policy, _, _, _ = selection
    model = _RecordingModel(responses=[AIMessage(content="Done")])
    with chat_model_build(policy, room=room):
        graph = build_agent(
            model, [], "Help", middleware=[PIIMiddleware("email", strategy="redact")]
        )
    await graph.ainvoke({"messages": [HumanMessage(content="Use the file")]}, _config())
    assert len(model.seen) == 1
    payload = repr(model.seen[0])
    assert "Selected V1 material" in payload and "[REDACTED_EMAIL]" in payload
    assert "fixture@example.test" not in payload


class _FailingProvider(_RecordingModel):
    before_failure: Callable[[], Awaitable[None]]

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        self.seen.append(list(messages))
        await self.before_failure()
        raise TimeoutError("primary provider timed out")


async def test_instruction_selects_immutable_v1_with_no_files_on_message(
    db: AsyncSession,
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    work = await make_direct_work(db)
    target = f"room:{work.room.id}"
    agent = work.agents[0]
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(
            ("can_edit_room", target),
            ("can_revoke", target),
            ("can_use", f"llm_model:{agent.model_id}"),
        ),
    )
    await bind_request_authz(authz)
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    room_id, message_id = work.room.id, work.message.id
    v1, _ = await register_file(
        db,
        work.actor,
        room_id=room_id,
        command_id=uuid4(),
        filename="instructions.txt",
        media_type="text/plain",
        content=b"Approved version one",
        authz=authz,
    )
    await register_file(
        db,
        work.actor,
        room_id=room_id,
        command_id=uuid4(),
        file_id=v1.file_id,
        expected_version=1,
        filename="instructions.txt",
        media_type="text/plain",
        content=b"Newer version two",
        authz=authz,
    )
    headers = {"X-CSRF-Token": await _authorize_client(raw_client, work.actor)}
    command = {
        "operation": "room_instructions",
        "clientRequestId": str(uuid4()),
        "expectedVersion": 0,
        "text": "Use the approved manual.",
        "fileVersionIds": [str(v1.id)],
    }
    response = await raw_client.post(
        f"{ROOMS}/{room_id}/commands", json=_input(str(room_id), command), headers=headers
    )
    assert response.status_code == 200, response.text
    request = await admit_room_request(
        db, work.actor, message_id=message_id, agent_ids=[agent.id], authz=authz
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery is not None and delivery.conversation_id is not None
    await db.commit()
    monkeypatch.setattr(worker, "async_session", TestSession)
    monkeypatch.setattr(worker, "launch_claimed_input", AsyncMock())
    claimed = await worker.dispatch_next_for_conversation(delivery.conversation_id)
    assert claimed is not None and claimed.run_id is not None
    run = await db.get_one(ConversationRun, claimed.run_id, with_for_update=True)
    await mark_prepared_running("room-material-test", room_work=True)(db, run)
    await db.commit()
    room = await room_context_for_run(db, claimed.run_id, actor=work.actor, authz=authz)
    monkeypatch.setattr(materials, "tenant_session", lambda _room: nullcontext(db))
    model = _RecordingModel(responses=[AIMessage(content="Ready")])
    with chat_model_build(await read_room_publication_policy(db, room.tenant_id), room=room):
        graph = build_agent(model, [], "Help")
    state = {"messages": [HumanMessage(content="Read the approved manual.")]}
    await graph.ainvoke(state, _config())
    assert len(model.seen) == 1
    payload = repr(model.seen[0])
    assert "Approved version one" in payload and "instructions.txt" in payload
    assert "Newer version two" not in payload and str(v1.id) not in payload

    async def withdraw() -> None:
        await revoke_file(
            db, work.actor, room_id=room_id, version_id=v1.id, command_id=uuid4(), authz=authz
        )

    primary = _FailingProvider(responses=[], before_failure=withdraw)
    fallback = _RecordingModel(responses=[AIMessage(content="Should never run")])
    with chat_model_build(await read_room_publication_policy(db, room.tenant_id), room=room):
        retrying = build_agent(primary, [], "Help", middleware=[ModelFallbackMiddleware(fallback)])
    with pytest.raises(NotFoundError):
        await retrying.ainvoke(state, _config())
    assert len(primary.seen) == 1 and not fallback.seen
    with pytest.raises(NotFoundError):
        await graph.ainvoke(state, _config())
    assert len(model.seen) == 1
