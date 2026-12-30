"""A share link publishes one moment of a conversation, until the owner publishes again."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.exceptions import AppError
from app.models.conversation import SETTINGS_TEST_SOURCE, Conversation
from app.models.share_link import ShareLink
from app.services import share_cache, share_service, share_snapshot
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession


class Shared:
    def __init__(self, harness: Any, client: AsyncClient) -> None:
        self.harness, self.client = harness, client
        self.conversation_id = harness.seeded.request.conversation_id
        self.context = harness.seeded.graph.context
        self.token = ""

    async def turn(self, question: str, answer: str, run_id: Any = None) -> None:
        self.harness.script([AIMessage(answer)])
        row = await ekit.run_through_worker(
            self.harness,
            run_id or await ekit.queued_run(self.harness),
            await ekit.entry_cfg(self.harness),
            {"messages": [{"role": "user", "content": question}]},
            execute_agent_stream_langgraph,
        )
        assert row.status == "completed", row.error_code

    async def publish(self, again: bool = False) -> None:
        call = (
            share_service.update_share_snapshot
            if again
            else share_service.create_or_get_active_share
        )
        async with TestSession() as db:
            link = await call(
                db, await db.get_one(Conversation, self.conversation_id), self.context
            )
            self.token = link.share_token

    async def view(self) -> dict[str, Any]:
        response = await self.client.get(f"/api/shares/{self.token}")
        assert response.status_code == 200, response.text
        return response.json()

    async def visible(self) -> list[str]:
        return [m["content"] for m in (await self.view())["messages"]]

    async def rename(self, title: str) -> None:
        async with TestSession() as db:
            row = await db.get_one(Conversation, self.conversation_id)
            row.title = title
            await db.commit()
        share_cache.clear_all()

    async def outdated(self) -> bool:
        async with TestSession() as db:
            links = await db.scalars(select(ShareLink).where(ShareLink.share_token == self.token))
            conv = await db.get_one(Conversation, self.conversation_id)
            return await share_service.has_unpublished_changes(db, links.one(), conv, self.context)


@pytest.fixture
async def shared(raw_client: AsyncClient, db, tmp_path, monkeypatch) -> Shared:
    saver = InMemorySaver()
    monkeypatch.setattr(kit, "InMemorySaver", lambda: saver)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr("app.services.conversation_run_worker.get_checkpointer", lambda: saver)
    monkeypatch.setattr("app.database.async_session", TestSession)
    harness = await ekit.setup(db, tmp_path, monkeypatch, [AIMessage("첫 답")], with_child=False)
    out = Shared(harness, raw_client)
    await out.turn("첫 질문", "첫 답", harness.seeded.run_id)
    await out.publish()
    return out


@pytest.mark.parametrize("cached", [True, False])
async def test_later_messages_stay_private_until_the_owner_publishes_again(
    shared: Shared, cached: bool
) -> None:
    assert await shared.visible() == ["첫 질문", "첫 답"]
    assert not await shared.outdated()

    await shared.turn("비밀 질문", "비밀 답")
    if not cached:
        share_cache.clear_all()
    view = await shared.view()
    assert [m["content"] for m in view["messages"]] == ["첫 질문", "첫 답"]
    assert "비밀" not in str(view)
    assert await shared.outdated()

    token = shared.token
    await shared.publish(again=True)
    assert shared.token == token
    assert await shared.visible() == ["첫 질문", "첫 답", "비밀 질문", "비밀 답"]
    assert not await shared.outdated()


async def test_a_rename_stays_private_and_publishing_again_shows_it_at_once(shared: Shared) -> None:
    before = (await shared.view())["conversation_title"]
    await shared.rename("인수 협상 준비")
    assert (await shared.view())["conversation_title"] == before
    assert await shared.outdated()
    await shared.publish(again=True)
    assert (await shared.view())["conversation_title"] == "인수 협상 준비"
    assert not await shared.outdated()


async def test_a_name_given_after_sharing_an_unnamed_conversation_stays_private(
    shared: Shared,
) -> None:
    async with TestSession() as db:
        await db.execute(update(Conversation).values(title=None))
        await db.commit()
    await shared.publish(again=True)
    await shared.rename("인수 협상 준비")
    assert (await shared.view())["conversation_title"] is None


async def test_a_link_made_before_pins_shows_what_its_conversation_held_then(
    shared: Shared,
) -> None:
    async with TestSession() as db:
        await db.execute(update(ShareLink).values(checkpoint_id=None, snapshot_at=None))
        await db.commit()
    await shared.turn("비밀 질문", "비밀 답")
    share_cache.clear_all()
    assert await shared.visible() == ["첫 질문", "첫 답"]


async def test_a_missing_pin_hides_the_link_instead_of_showing_the_newest_state(
    shared: Shared,
) -> None:
    async with TestSession() as db:
        await db.execute(
            update(ShareLink).values(checkpoint_id="1f000000-0000-6000-8000-000000000000")
        )
        await db.commit()
    response = await shared.client.get(f"/api/shares/{shared.token}")
    assert response.status_code == 404


async def test_a_link_revoked_while_it_is_being_updated_stays_closed(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shared.turn("비밀 질문", "비밀 답")
    current = share_snapshot.current_pin

    async def revoked_meanwhile(*args: Any) -> share_snapshot.SnapshotPin:
        async with TestSession() as other:
            await share_service.revoke_share(other, shared.conversation_id, shared.context)
        return await current(*args)

    monkeypatch.setattr(share_snapshot, "current_pin", revoked_meanwhile)
    with pytest.raises(AppError) as refused:
        await shared.publish(again=True)
    assert refused.value.status == 404
    async with TestSession() as db:
        link = (await db.scalars(select(ShareLink))).one()
    assert link.revoked_at is not None
    assert (await shared.client.get(f"/api/shares/{shared.token}")).status_code == 404


async def test_a_conversation_that_can_no_longer_be_shared_is_not_updated(shared: Shared) -> None:
    async with TestSession() as db:
        await db.execute(update(Conversation).values(source=SETTINGS_TEST_SOURCE))
        await db.commit()
    with pytest.raises(AppError):
        await shared.publish(again=True)
