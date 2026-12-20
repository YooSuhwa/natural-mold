"""Runner-visible introductions and independently readable, active capabilities."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import agents_permissions, is_owner
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import read_private_text_policy
from app.error_codes import conversation_not_found
from app.schemas.moldy import CandidateKind
from app.services.agent_access_views import authorized_agent
from app.services.moldy_candidates import exact_targets
from app.services.moldy_context import stale_context


async def _facts(db: AsyncSession, ctx: OrgContext, chosen: list[dict]) -> list[dict]:
    authz = current_authz()
    rows = []
    for item in chosen:
        agent = await authorized_agent(db, authz, ctx, UUID(item["id"]), "can_run")
        if agent.is_moldy_managed or agent.status != "active" or agent.archived_at:
            raise conversation_not_found()
        if agent.updated_at.isoformat() != item["revision"] or agent.name != item["label"]:
            raise stale_context()
        rows.append(agent)
    grants = await agents_permissions(authz, ctx, [(a.id, is_owner(a, ctx)) for a in rows])
    facts = []
    kinds: set[CandidateKind] = set()
    for agent in rows:
        links: list[tuple[CandidateKind, UUID]] = []
        if "can_view_config" in grants[agent.id]:
            links = [
                *(
                    ("skill", link.skill_id)
                    for link in agent.skill_links
                    if link.link_status == "active"
                ),
                *(
                    ("tool", link.tool_id)
                    for link in agent.tool_links
                    if link.link_status == "active"
                ),
                *(
                    ("mcp_tool", link.mcp_tool_id)
                    for link in agent.mcp_tool_links
                    if link.link_status == "active"
                ),
            ]
            kinds.update(kind for kind, _ in links)
        facts.append((agent.description, tuple(agent.opener_questions or ()), links))
    visible = await exact_targets(db, ctx, authz, kinds)
    return [
        {
            "description": description or "",
            "examples": list(examples)[:4],
            "capabilities": [visible[key].label for key in links if key in visible][:12],
        }
        for description, examples, links in facts
    ]


async def introductions(db: AsyncSession, ctx: OrgContext, chosen: list[dict]) -> list[dict]:
    policy = await read_private_text_policy(db, ctx.tenant_id)
    facts = await _facts(db, ctx, chosen)

    async def safe(value: str) -> str:
        return await inspect_text(policy, value[:240], direction="egress") if value else ""

    output = []
    for fact in facts:
        output.append(
            {
                "description": await safe(fact["description"]),
                "examples": [await safe(value) for value in fact["examples"]],
                "capabilities": [await safe(value) for value in fact["capabilities"]],
            }
        )
    if facts != await _facts(db, ctx, chosen) or policy != await read_private_text_policy(
        db, ctx.tenant_id
    ):
        raise stale_context()
    return output
