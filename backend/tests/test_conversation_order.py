"""The conversation list follows the last message, not the last write to the row."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.models.conversation import Conversation
from tests.conftest import TestSession
from tests.test_shares_router import _seed_conversation

OLD = datetime(2026, 6, 1, 9, 0, 0, tzinfo=UTC)


async def _set(conv, **values) -> None:
    async with TestSession() as db:
        await db.execute(update(Conversation).where(Conversation.id == conv).values(**values))
        await db.commit()


@pytest.mark.parametrize(
    ("method", "path", "body", "pinned"),
    [
        ("POST", "/read", None, False),
        ("PATCH", "", {"is_pinned": False}, True),
        ("PATCH", "", {"is_pinned": True}, False),
        ("PATCH", "", {"title": "새 이름"}, False),
    ],
)
async def test_housekeeping_leaves_the_order_and_the_shown_time(
    client: AsyncClient, method: str, path: str, body: dict | None, pinned: bool
) -> None:
    old, recent = await _seed_conversation(), await _seed_conversation()
    await _set(old, last_activity_at=OLD, unread_count=3, is_pinned=pinned)
    await _set(recent, last_activity_at=OLD + timedelta(days=30))
    response = await client.request(method, f"/api/conversations/{old}{path}", json=body)
    assert response.status_code == 200
    items = (await client.get("/api/conversations/page")).json()["items"]
    shown = [item for item in items if item["id"] in (str(old), str(recent))]
    assert [item["id"] for item in shown] == [str(recent), str(old)]
    assert datetime.fromisoformat(shown[1]["last_activity_at"]) == OLD


async def test_the_lists_of_one_agent_follow_the_last_message(client: AsyncClient) -> None:
    written, renamed = await _seed_conversation(), await _seed_conversation()
    async with TestSession() as db:
        agent = await db.scalar(select(Conversation.agent_id).where(Conversation.id == written))
    await _set(written, last_activity_at=OLD + timedelta(days=1), updated_at=datetime(2026, 6, 2))
    await _set(renamed, agent_id=agent, last_activity_at=OLD, updated_at=datetime(2026, 12, 1))
    rows = (await client.get(f"/api/agents/{agent}/conversations")).json()
    page = (await client.get(f"/api/agents/{agent}/conversations/page")).json()["items"]
    assert [row["id"] for row in rows] == [str(written), str(renamed)]
    assert [row["id"] for row in page] == [str(written), str(renamed)]


async def test_pages_never_skip_or_repeat(client: AsyncClient) -> None:
    ids = [await _seed_conversation() for _ in range(5)]
    for days, conv in enumerate(ids):
        await _set(
            conv,
            last_activity_at=OLD + timedelta(days=days),
            updated_at=datetime(2026, 1, 1 + days),
        )
    seen, cursor = [], None
    for _ in range(9):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await client.get("/api/conversations/page", params=params)).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    mine = [item for item in seen if item in {str(conv) for conv in ids}]
    assert mine == [str(conv) for conv in reversed(ids)]
