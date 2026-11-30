"""G-01: a configured middleware that does not run as stored is a readiness item.

A skipped one (disabled or unknown type) is optional, so the agent is ``limited``; OpenAI
moderation on an agent without an OpenAI model fails the run, so it is required and the
agent is ``blocked`` before the run starts.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import legacy_service
from app.models.agent import Agent
from app.models.model import Model
from tests.authz.e01_support import THIRD_USER_ID, add_agent, add_member, seed
from tests.authz.f05_support import CALLER
from tests.authz.g01_support import assess


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)
    await add_member(db, THIRD_USER_ID)


async def _agent(db: AsyncSession, configs: list[dict], *, provider: str = "openai") -> Agent:
    agent = await add_agent(db, owner=CALLER)
    model = await db.get(Model, agent.model_id)
    assert model is not None
    model.provider = provider
    agent.middleware_configs = configs
    await db.commit()
    return agent


def _middleware(readiness) -> list[tuple[str | None, str, bool]]:
    return [(i.name, i.result, i.required) for i in readiness.items if i.kind == "middleware"]


async def test_a_disabled_middleware_is_an_optional_item(db: AsyncSession) -> None:
    agent = await _agent(
        db, [{"type": "shell_tool", "params": {}}, {"type": "tool_retry", "params": {}}]
    )
    readiness = await assess(db, agent, legacy_service())

    assert _middleware(readiness) == [("쉘 명령어 실행", "unavailable", False)]
    assert readiness.overall == "limited"


async def test_moderation_without_an_openai_model_blocks_the_run(db: AsyncSession) -> None:
    agent = await _agent(db, [{"type": "openai_moderation", "params": {}}], provider="anthropic")
    readiness = await assess(db, agent, legacy_service())

    assert _middleware(readiness) == [("OpenAI 콘텐츠 모더레이션", "unavailable", True)]
    assert readiness.overall == "blocked"


async def test_moderation_on_an_openai_model_and_working_middleware_add_nothing(
    db: AsyncSession,
) -> None:
    agent = await _agent(
        db, [{"type": "openai_moderation", "params": {}}, {"type": "tool_retry", "params": {}}]
    )
    readiness = await assess(db, agent, legacy_service())

    assert _middleware(readiness) == []
    assert readiness.overall == "ready"
