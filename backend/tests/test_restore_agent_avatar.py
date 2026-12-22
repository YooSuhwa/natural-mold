from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from scripts.restore_agent_avatar import restore_agent_avatar
from tests.conftest import TestSession, make_agent, make_model

CURRENT = f"/data/agents/a/render-{uuid4()}.png"


@pytest.mark.parametrize(
    ("previous", "source"),
    [
        (f"/data/agents/a/render-{uuid4()}.png", "3d"),
        (None, None),
        ("/data/agents/a/avatar.png", "generated"),
        ("/data/agents/a/avatar.builder.webp", "generated"),
    ],
    ids=["render", "none", "avatar", "builder"],
)
async def test_restore_swaps_the_paths_bumps_the_version_and_clears_both_versions(
    db: AsyncSession, previous: str | None, source: str | None
) -> None:
    model = await make_model(db)
    agent = await make_agent(
        db,
        model_id=model.id,
        image_path=CURRENT,
        previous_image_path=previous,
        image_source="3d",
        image_appearance_version=7,
        image_capture_version=1,
    )
    await db.commit()
    before = agent.updated_at

    result = await restore_agent_avatar(agent.id, maker=TestSession)

    async with TestSession() as check:
        stored = await check.get(Agent, agent.id)
    assert stored is not None
    assert (stored.image_path, stored.previous_image_path) == (previous, CURRENT)
    assert stored.image_source == source
    assert stored.image_appearance_version is None and stored.image_capture_version is None
    assert stored.updated_at > before
    assert (result.image_path, result.previous_image_path, result.image_source) == (
        previous,
        CURRENT,
        source,
    )


async def test_restore_reports_an_unknown_agent() -> None:
    with pytest.raises(LookupError):
        await restore_agent_avatar(uuid4(), maker=TestSession)
