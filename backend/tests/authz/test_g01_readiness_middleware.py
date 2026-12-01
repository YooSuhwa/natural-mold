"""G-01: a configured middleware that does not run as stored is a readiness item.

A skipped one (disabled or unknown type) is optional, so the agent is ``limited``; OpenAI
moderation on an agent without an OpenAI model fails the run, so it is required and the
agent is ``blocked`` before the run starts.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import legacy_service
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.model import Model
from app.services import readiness_service
from app.services.readiness_service import Readiness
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


async def test_a_caller_who_cannot_view_settings_counts_each_skipped_middleware(
    db: AsyncSession,
) -> None:
    """Middleware items have no id: none of them is taken for another's duplicate."""
    agent = await _agent(
        db, [{"type": "shell_tool", "params": {}}, {"type": "legacy_x", "params": {}}]
    )
    readiness = await assess(db, agent, legacy_service())
    body = readiness_service.present(Readiness(readiness.agent, readiness.items, frozenset()))

    assert [i for i in body["items"] if i["kind"] == "middleware"] == [
        {"kind": "middleware", "count": 2, "required": False, "result": "unavailable"}
    ]


async def test_the_summary_counts_each_skipped_middleware(db: AsyncSession) -> None:
    agent = await _agent(
        db, [{"type": "shell_tool", "params": {}}, {"type": "legacy_x", "params": {}}]
    )
    readiness = await assess(db, agent, legacy_service())

    assert readiness_service.summary(readiness) == {
        "overall": "limited",
        "counts": {"ready": 1, "unavailable": 2},
    }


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


async def test_a_middleware_model_on_another_provider_blocks_the_run(db: AsyncSession) -> None:
    """Only the agent's own provider key reaches a middleware model."""
    agent = await _agent(
        db, [{"type": "llm_tool_selector", "params": {"model": "anthropic:claude-haiku-4-5"}}]
    )
    readiness = await assess(db, agent, legacy_service())

    assert _middleware(readiness) == [("도구 자동 선택", "unavailable", True)]
    assert readiness.overall == "blocked"


async def test_a_childs_failing_middleware_blocks_even_on_an_optional_link(
    db: AsyncSession,
) -> None:
    """The child is prepared with the parent, so its failure fails the parent run."""
    parent = await _agent(db, [])
    child = await _agent(
        db,
        [{"type": "openai_moderation", "params": {}}, {"type": "shell_tool", "params": {}}],
        provider="anthropic",
    )
    db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id))  # optional
    await db.commit()
    readiness = await assess(db, parent, legacy_service())

    assert sorted(_middleware(readiness), key=str) == sorted(
        [
            ("OpenAI 콘텐츠 모더레이션", "unavailable", True),
            ("쉘 명령어 실행", "unavailable", False),
        ],
        key=str,
    )
    assert readiness.overall == "blocked"
