from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Literal

import pytest
from httpx import AsyncClient

from app.agent_runtime.event_broker import EventBroker
from app.agent_runtime.event_broker import registry as broker_registry
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.organization import OrganizationMember
from app.routers import conversation_agent_protocol_attach as attach
from app.routers import conversation_agent_protocol_thread_stream as thread_stream
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent


@pytest.fixture
async def owned_broker() -> AsyncIterator[tuple[uuid.UUID, uuid.UUID, EventBroker]]:
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        run = ConversationRun(
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            user_id=conversation.user_id,
            org_id=conversation.org_id,
            tenant_id=conversation.tenant_id,
            source="chat",
            status="running",
            is_active=True,
            owner_generation=2,
            owner_token=uuid.uuid4(),
            worker_instance_id="next-owner",
            last_event_id="durable-cursor",
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    broker = broker_registry.get_or_create(str(run_id), conversation_id=str(conversation_id))
    broker.owner_generation = 1
    broker.publish_nowait(
        {
            "id": "buffered",
            "event": "message",
            "data": {
                "type": "event",
                "method": "messages",
                "seq": 1,
                "event_id": "buffered",
                "params": {"namespace": [], "data": {"chunk": "from-local"}},
            },
        }
    )
    try:
        yield conversation_id, run_id, broker
    finally:
        broker.close()


def _url(conversation_id: uuid.UUID) -> str:
    return f"/api/conversations/{conversation_id}/langgraph/threads/{conversation_id}/stream/events"


@pytest.mark.asyncio
async def test_protocol_attach_retries_with_durable_cursor_for_remote_owner(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, run_id, _ = owned_broker
    monkeypatch.setattr(attach, "_RUN_ATTACH_SETTLE_SECONDS", 0.01)
    response = await asyncio.wait_for(
        client.post(_url(conversation_id), json={"channels": ["messages"]}), timeout=2
    )
    assert response.status_code == 409
    assert response.json()["error"] == "RUN_ATTACH_RETRY"
    assert response.json()["last_event_id"] == "durable-cursor"
    assert response.json()["run_id"] == str(run_id)
    assert "from-local" not in response.text


@pytest.mark.asyncio
async def test_protocol_attach_rechecks_terminal_from_remote_while_waiting(
    client: AsyncClient, owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker]
) -> None:
    conversation_id, run_id, _ = owned_broker

    async def finish() -> None:
        await asyncio.sleep(0.05)
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            run.status, run.is_active = "completed", False
            db.add(
                MessageEvent(
                    conversation_id=conversation_id,
                    assistant_msg_id=str(run_id),
                    events=[
                        stored_protocol_event(
                            run_id=str(run_id),
                            thread_id=str(conversation_id),
                            seq=1,
                            method="messages",
                            data={"chunk": "from-remote"},
                            event_id="durable-result",
                        )
                    ],
                    last_event_id="durable-result",
                    status="completed",
                )
            )
            await db.commit()

    response, _ = await asyncio.wait_for(
        asyncio.gather(
            client.post(_url(conversation_id), json={"channels": ["messages"]}), finish()
        ),
        timeout=3,
    )
    assert response.status_code == 200
    assert response.headers["x-resume-mode"] == "replay"
    assert "from-remote" in response.text
    assert "from-local" not in response.text


@pytest.mark.asyncio
async def test_live_protocol_attach_closes_after_silent_owner_change(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, run_id, broker = owned_broker
    broker.owner_generation = 2
    monkeypatch.setattr(attach, "_RUN_OWNER_POLL_SECONDS", 0.02)

    async def take_over() -> None:
        await broker.wait_until_subscribed()
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            run.owner_generation += 1
            run.owner_token = uuid.uuid4()
            await db.commit()

    response, _ = await asyncio.wait_for(
        asyncio.gather(
            client.post(_url(conversation_id), json={"channels": ["messages"]}), take_over()
        ),
        timeout=3,
    )
    assert response.status_code == 200
    assert response.headers["x-resume-mode"] == "live"
    assert response.text.count("from-local") == 1
    assert not broker.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_enabled", [False, True])
async def test_fixed_local_broker_stops_after_membership_revocation(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
    recovery_enabled: bool,
) -> None:
    conversation_id, run_id, broker = owned_broker
    broker.owner_generation = 0
    async with TestSession() as db:
        run = await db.get(ConversationRun, run_id)
        assert run is not None
        run.owner_generation = 0
        membership_key = (run.org_id, run.user_id)
        await db.commit()

    monkeypatch.setattr(attach.settings, "chat_run_recovery_enabled", recovery_enabled)
    monkeypatch.setattr(attach, "_RUN_OWNER_POLL_SECONDS", 0.02)

    async def revoke() -> None:
        await broker.wait_until_subscribed()
        async with TestSession() as db:
            member = await db.get(OrganizationMember, membership_key)
            assert member is not None
            member.status = "suspended"
            await db.commit()

    response, _ = await asyncio.wait_for(
        asyncio.gather(
            client.post(_url(conversation_id), json={"channels": ["messages"]}), revoke()
        ),
        timeout=3,
    )
    assert response.status_code == 200
    assert response.text.count("from-local") == 1
    assert not broker.is_closed


@pytest.mark.asyncio
async def test_thread_replay_ends_cleanly_after_view_is_revoked(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, _, _ = owned_broker

    async def revoked(scope_id: uuid.UUID, context: OrgContext) -> None:
        assert scope_id == conversation_id
        raise AppError(code="forbidden", message="view revoked", status=403)

    monkeypatch.setattr(thread_stream, "_load_replay_events", revoked)
    response = await client.post(_url(conversation_id), json={})
    assert response.status_code == 200
    assert response.headers["x-resume-mode"] == "thread"
    assert response.content == b""


@pytest.mark.asyncio
async def test_broker_checks_new_publication_before_the_next_periodic_read(
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker], monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation_id, run_id, broker = owned_broker
    broker.owner_generation = 0
    monkeypatch.setattr(attach.settings, "chat_run_recovery_enabled", False)
    monkeypatch.setattr(attach, "_RUN_OWNER_POLL_SECONDS", 30)
    stream = attach.broker_events_while_owned(
        broker, after_id=None, conversation_id=conversation_id, context=unit_context(TEST_USER_ID)
    )
    async with aclosing(stream):
        assert (await anext(stream))["id"] == "buffered"
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            member = await db.get(OrganizationMember, (run.org_id, run.user_id))
            assert member is not None
            member.status = "suspended"
            await db.commit()

        broker.publish_nowait({"id": "", "event": "message", "data": {"chunk": "new output"}})
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), timeout=2)


@pytest.mark.parametrize(
    ("route", "status"),
    [("run", "completed"), ("resume", "canceled"), ("ag-ui", "completed"), ("v3", "stale")],
)
async def test_same_owner_commit_before_publication_delivers_tail_once(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    status: Literal["completed", "canceled", "stale"],
) -> None:
    from app.services import conversation_run_service, trace_storage

    conversation_id, run_id, broker = owned_broker
    broker.owner_generation = 2
    after_commit = asyncio.Event()
    monkeypatch.setattr(attach, "_RUN_OWNER_POLL_SECONDS", 0.03)
    check_owner = attach._broker_owner_state
    initial_check = True

    async def check_after_commit(
        candidate: EventBroker,
        candidate_conversation_id: uuid.UUID,
        context: OrgContext,
        *,
        fixed: bool,
    ) -> tuple[bool, bool]:
        nonlocal initial_check
        if initial_check:
            initial_check = False
        else:
            # The SQLite fixture shares one connection across sessions. Let the
            # writer finish before a polling reader can roll back that connection.
            await after_commit.wait()
        return await check_owner(candidate, candidate_conversation_id, context, fixed=fixed)

    monkeypatch.setattr(attach, "_broker_owner_state", check_after_commit)
    payload = stored_protocol_event(
        run_id=str(run_id),
        thread_id=str(conversation_id),
        seq=2,
        method="messages",
        data={"chunk": "durable-tail"},
        event_id="second",
    )

    async def finish() -> None:
        await broker.wait_until_subscribed()
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            await trace_storage.append_events(
                db,
                conversation_id=conversation_id,
                assistant_msg_id=str(run_id),
                events_chunk=[
                    {"id": "buffered", "event": "message", "data": {"chunk": "from-local"}},
                    dict(payload),
                ],
            )
            await conversation_run_service.finalize_run_outputs_for_status(
                db,
                run,
                status,
                terminal_event={
                    "id": f"{run_id}-{status}",
                    "event": "message_end",
                    "data": {"usage": {}, "content": "", "status": status},
                },
            )
            run.status, run.is_active = status, False
            await db.commit()
        after_commit.set()
        # The local worker may even disappear before publishing the terminal event.

    path = f"/api/conversations/{conversation_id}"
    match route:
        case "run":
            request = client.get(f"{path}/runs/{run_id}/stream")
        case "resume":
            request = client.get(f"{path}/stream", params={"run_id": str(run_id)})
        case "ag-ui":
            request = client.get(f"{path}/runs/{run_id}/ag-ui-stream")
        case _:
            request = client.post(_url(conversation_id), json={"channels": ["messages"]})

    response, _ = await asyncio.wait_for(asyncio.gather(request, finish()), timeout=15)
    assert after_commit.is_set()
    assert response.status_code == 200
    assert response.headers["x-resume-mode"] == "live"
    if route == "ag-ui":
        assert response.text.count("event: RUN_FINISHED\n") == 1
    else:
        assert response.text.count("from-local") == 1
        assert response.text.count("durable-tail") == 1
        if route != "v3":
            assert response.text.count("id: " + f"{run_id}-{status}\n") == 1


@pytest.mark.parametrize("deny", ["other-generation", "revoked", "rolled-back"])
async def test_local_attach_excludes_unavailable_terminal(
    client: AsyncClient,
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    monkeypatch: pytest.MonkeyPatch,
    deny: str,
) -> None:
    conversation_id, run_id, broker = owned_broker
    broker.owner_generation = 2
    monkeypatch.setattr(attach, "_RUN_OWNER_POLL_SECONDS", 0.03)

    async def stop() -> None:
        await broker.wait_until_subscribed()
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            run.status, run.is_active = "completed", False
            db.add(
                MessageEvent(
                    conversation_id=conversation_id,
                    assistant_msg_id=str(run_id),
                    events=[
                        {"id": "hidden", "event": "message_end", "data": {"status": "completed"}}
                    ],
                    status="completed",
                    last_event_id="hidden",
                )
            )
            if deny == "other-generation":
                run.owner_generation += 1
            if deny == "revoked":
                member = await db.get(OrganizationMember, (run.org_id, run.user_id))
                assert member is not None
                member.status = "suspended"
            if deny == "rolled-back":
                await db.rollback()
            else:
                await db.commit()
        broker.close()

    response, _ = await asyncio.wait_for(
        asyncio.gather(
            client.get(f"/api/conversations/{conversation_id}/runs/{run_id}/stream"), stop()
        ),
        timeout=4,
    )
    assert response.status_code == 200
    assert "hidden" not in response.text


@pytest.mark.parametrize("ag_ui", [False, True])
async def test_displaced_owner_cannot_send_an_evicted_cursor_notice(
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    ag_ui: bool,
) -> None:
    from app.routers.conversation_ag_ui import _broker_ag_ui_generator
    from app.routers.conversation_runs import _broker_run_generator

    conversation_id, run_id, broker = owned_broker
    context = unit_context(TEST_USER_ID)
    if ag_ui:
        stream = _broker_ag_ui_generator(
            broker, "evicted:ag:0", conversation_id=conversation_id, run_id=run_id, context=context
        )
    else:
        stream = _broker_run_generator(
            broker, "evicted", conversation_id=conversation_id, context=context
        )
    assert [frame async for frame in stream] == []


@pytest.mark.parametrize("generation", [0, 2])
@pytest.mark.parametrize("ag_ui", [False, True])
async def test_commit_before_first_broker_read_respects_evicted_resume_cursor(
    owned_broker: tuple[uuid.UUID, uuid.UUID, EventBroker],
    ag_ui: bool,
    generation: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.routers.conversation_ag_ui import _broker_ag_ui_generator
    from app.routers.conversation_runs import _broker_run_generator

    cid, rid, broker = owned_broker
    broker.owner_generation = generation
    monkeypatch.setattr(attach.settings, "chat_run_recovery_enabled", True)
    context = unit_context(TEST_USER_ID)
    prefix = {"id": "prefix", "event": "content_delta", "data": {"delta": "do-not-replay"}}
    middle = {
        "id": "middle",
        "event": "message_start",
        "data": {"id": str(rid), "role": "assistant"},
    }
    end = {
        "id": "last",
        "event": "message_end",
        "data": {"content": "", "usage": {}, "status": "completed"},
    }
    async with TestSession() as db:
        run = await db.get(ConversationRun, rid)
        assert run is not None
        run.owner_generation = generation
        run.status, run.is_active, run.last_event_id = "completed", False, "last"
        db.add(
            MessageEvent(
                conversation_id=cid,
                assistant_msg_id=str(rid),
                events=[prefix, middle, end],
                last_event_id="last",
                status="completed",
            )
        )
        await db.commit()
    if ag_ui:
        stream = _broker_ag_ui_generator(
            broker, "middle:ag:0", conversation_id=cid, run_id=rid, context=context
        )
    else:
        stream = _broker_run_generator(broker, "middle", conversation_id=cid, context=context)
    frames = "".join([frame async for frame in stream])
    assert "do-not-replay" not in frames
    assert "broker_gap" not in frames
    if ag_ui:
        assert "id: middle:ag:0\n" not in frames
        assert frames.count("id: middle:ag:1\n") == 1
        assert frames.count("event: RUN_FINISHED\n") == 1
    else:
        assert "id: middle\n" not in frames
        assert frames.count("id: last\n") == 1
