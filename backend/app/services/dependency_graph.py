"""Validate the graph before aggregating paths or creating any links."""

from collections import deque
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import ValidationError
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink


def topological[K](edges: Iterable[tuple[K, K]]) -> list[K]:
    graph: dict[K, list[K]] = {}
    degree: dict[K, int] = {}
    for a, b in edges:
        graph.setdefault(a, []).append(b)
        degree.setdefault(a, 0)
        degree[b] = degree.get(b, 0) + 1
    result = []
    ready = deque(k for k, v in degree.items() if v == 0)
    while ready:
        a = ready.popleft()
        result.append(a)
        for b in graph.get(a, []):
            degree[b] -= 1
            if degree[b] == 0:
                ready.append(b)
    if len(result) != len(degree):
        raise ValidationError(
            "delegation_cycle", "하위 에이전트나 도구 연결이 순환합니다. 연결을 확인해 주세요."
        )
    return result


async def check_children(
    db: AsyncSession, ctx: OrgContext, parent: UUID, children: list[UUID]
) -> set[UUID]:
    """Validate before resolving dependencies and return all reachable agent IDs."""
    if not children:
        return {parent}
    link = AgentSubAgentLink
    edges = [(parent, i) for i in children]
    seen = {parent}
    frontier = set(children) - seen
    while frontier:
        seen.update(frontier)
        rows = (
            await db.execute(
                select(link.parent_agent_id, link.sub_agent_id)
                .join(Agent, Agent.id == link.parent_agent_id)
                .where(
                    Agent.tenant_id == ctx.tenant_id,
                    Agent.org_id == ctx.org_id,
                    link.parent_agent_id.in_(frontier),
                )
            )
        ).all()
        edges.extend((a, b) for a, b in rows)
        frontier = {b for _, b in rows} - seen
    topological(edges)
    return seen
