"""``prepare_authorized_runtime``: the single run authorization boundary (D20, 11.0; F-06).

Every run path that binds tools, credentials or a model to an agent goes through here:
``RuntimeAccessPlanner`` decides the agent and each link for the 11.1 subject, then the
existing builders (``build_tools_config`` with ``RunCredentialResolver``,
``build_agent_skills``) resolve only what the plan allows. The result is what the
executors consume: allowed tool configs (decrypted values travel in them as before,
F-10 deviation), skill descriptors, the subagent links to prepare and the excluded
capabilities for the run start event. Calling the builders outside this module is a
test failure (``tests/authz/test_f06_runtime_paths.py``) unless the call site is listed
there with its reason.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from app.authz.runtime_access_planner import RuntimeAccessPlan, RuntimeAccessPlanner

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent_runtime.identity import AgentRunIdentity
    from app.authz.org_context import OrgContext
    from app.authz.service import AuthzService
    from app.models.agent import Agent

RunPath = Literal[
    "chat",
    "trigger",
    "api",
    "subagent",
]


@dataclass(frozen=True, slots=True)
class AuthorizedRuntime:
    path: RunPath
    plan: RuntimeAccessPlan
    tools_config: list[dict[str, Any]]
    agent_skills: list[dict[str, Any]]

    @property
    def connection_skipped(self) -> list[dict[str, Any]]:
        return list(self.plan.connection_skipped)

    @property
    def sub_agent_links(self) -> tuple[Any, ...]:
        return self.plan.sub_agent_links

    @property
    def excluded_capabilities(self) -> list[dict[str, str]]:
        return self.plan.excluded_capabilities


async def prepare_authorized_runtime(
    agent: Agent,
    *,
    path: RunPath,
    context: OrgContext,
    db: AsyncSession,
    identity: AgentRunIdentity | None,
    conversation_id: str | None = None,
    authz: AuthzService | None = None,
    root: bool = True,
    model_only: bool = False,
    parent_required: bool = True,
    preview: bool = False,
) -> AuthorizedRuntime:
    """``identity`` ``None``: a fixed run as the agent owner (triggers). ``root=False``:
    a child whose link its parent's plan already decided (``parent_required``: that link's
    ``required``). ``preview``: what the run would get, resolved read-only (the settings
    preview of the tool information block, 4-4): no token is refreshed and no connection
    fails it, and an optional link is left out as the run would leave it out."""
    plan = await plan_authorized_runtime(
        agent,
        context=context,
        identity=identity,
        authz=authz,
        root=root,
        parent_required=parent_required,
    )
    if model_only:
        return AuthorizedRuntime(path, plan, [], [])
    return await bind_authorized_runtime(
        plan,
        path=path,
        db=db,
        identity=identity,
        conversation_id=conversation_id,
        authz=authz,
        preview=preview,
    )


async def plan_authorized_runtime(
    agent: Agent,
    *,
    context: OrgContext,
    identity: AgentRunIdentity | None,
    authz: AuthzService | None = None,
    root: bool = True,
    parent_required: bool = True,
) -> RuntimeAccessPlan:
    """The decision step alone (legacy: the owner check, no query), for callers that must
    run their own cheap checks before credentials are resolved. A child's links are
    required only when its parent link is (``parent_required``, as readiness)."""
    plan = await RuntimeAccessPlanner(context, identity, authz).plan(agent, root=root)
    return plan if parent_required else replace(plan, parent_required=False)


def authorized_skills(plan: RuntimeAccessPlan) -> list[dict[str, Any]]:
    from app.services import chat_service

    return chat_service.build_agent_skills(plan.agent, plan.subject.context, plan=plan)


async def bind_authorized_runtime(
    plan: RuntimeAccessPlan,
    *,
    path: RunPath,
    db: AsyncSession,
    identity: AgentRunIdentity | None,
    conversation_id: str | None = None,
    authz: AuthzService | None = None,
    preview: bool = False,
) -> AuthorizedRuntime:
    """Resolve the allowed links' credentials (``RunCredentialResolver``) and skills."""
    from app.services import chat_service
    from app.skills.intake.evidence import verify

    reviewed: dict[str, str] = {}
    if plan.agent.is_moldy_managed:
        from app.authz.moldy_documents import approved_links
        from app.authz.moldy_links import approved_step, attached

        ctx = plan.subject.context
        defaults = await approved_links(db, ctx, plan.skill_links)
        skills = list(defaults)
        mcp = []
        if path == "chat":
            for tool_link in plan.mcp_tool_links:
                if step := await approved_step(db, ctx, tool_link, "mcp_tool"):
                    reviewed[str(tool_link.mcp_tool_id)] = str(step.id)
                    mcp.append(tool_link)
            for skill_link in plan.skill_links:
                if skill_link not in defaults and await attached(db, ctx, skill_link, "skill"):
                    skills.append(skill_link)
        plan = replace(
            plan, skill_links=tuple(skills), mcp_tool_links=tuple(mcp), sub_agent_links=()
        )
    proofs = {}
    definitions = {}
    for link in plan.skill_links:
        if link.skill is not None:
            evidence = await verify(db, plan.subject.context, link.skill)
            if evidence:
                proofs[str(link.skill.id)] = evidence.plan()
                if path in ("chat", "subagent") and not preview:
                    from app.authz.skill_execution_pins import skill_definition

                    definitions[str(link.skill.id)] = await skill_definition(
                        db,
                        plan.subject.context,
                        plan.subject.account_user_id,
                        link,
                        evidence.plan(),
                    )
    skipped: list[dict[str, Any]] = []
    tools_config = await chat_service.build_tools_config(
        plan.agent,
        context=plan.subject.context,
        db=db,
        conversation_id=conversation_id,
        identity=identity,
        authz=authz,
        plan=plan,
        skipped=skipped,
        read_only=preview,
        preview=preview,
    )
    if plan.agent.is_moldy_managed:
        for config in tools_config:
            if config.get("definition_key") == "mcp":
                config["moldy_connection"] = reviewed[config["mcp_tool_id"]]
    if skipped:
        plan = replace(plan, connection_skipped=tuple(skipped))
    descriptors = authorized_skills(plan)
    allowed: list[dict[str, Any]] | None = None
    for raw in descriptors:
        if (raw.get("execution_profile") or {}).get("tool_dependencies"):
            from app.skills.catalog_bindings import name_bindings, stand_ins, without_blocked

            ctx = plan.subject.context
            if allowed is None:
                profile = plan.agent.runtime_profile
                allowed, _ = await without_blocked(db, ctx, profile, tools_config)
            raw["tool_bindings"] = await name_bindings(db, ctx, raw, allowed)
            if waiting := stand_ins(skipped, plan.mcp_tool_links):
                found = await name_bindings(db, ctx, raw, [*allowed, *waiting])
                raw["tool_bindings"] = {**found, **raw["tool_bindings"]}
        if raw.get("id") in proofs:
            raw["inspection"] = proofs[raw["id"]]
            if pin := definitions.get(raw["id"]):
                raw.update(pin.fields())
    return AuthorizedRuntime(path, plan, tools_config, descriptors)


__all__ = [
    "AuthorizedRuntime",
    "RunPath",
    "authorized_skills",
    "bind_authorized_runtime",
    "plan_authorized_runtime",
    "prepare_authorized_runtime",
]
