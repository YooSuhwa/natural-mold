"""Transport-only tests inject a scoped key. test_search_dispatch covers real S0 claims."""

from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tool import AgentToolLink, Tool
from app.services.research_search_policy import ResearchSearchActor, reserve_attempt
from app.services.search_credentials import Prepared


async def registered_search(
    db: AsyncSession, actor: ResearchSearchActor, key: str, *, name: str | None = None
) -> str:
    tool = Tool(
        definition_key=key,
        name=name or key,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        user_id=actor.user_id,
    )
    db.add(tool)
    await db.flush()
    if actor.agent_id:
        db.add(AgentToolLink(agent_id=actor.agent_id, tool_id=tool.id))
    await db.commit()
    return str(tool.id)


def transport_scope(key: str):
    @asynccontextmanager
    async def fixture(actor, provider, payload):
        endpoint = await reserve_attempt(actor, provider)
        yield Prepared(
            "test", endpoint or "https://api.tavily.com/search", key if not endpoint else ""
        )

    return fixture
