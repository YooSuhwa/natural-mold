"""Load verified personal text instructions for a single selected main input."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.moldy_links import version
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.config import settings
from app.error_codes import conversation_not_found
from app.models.conversation_run import ConversationRun
from app.models.skill import AgentSkillLink, Skill
from app.services.moldy_context import stale_context


async def pins(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, items: list[dict]
) -> dict[str, str]:
    from app.authz.moldy_documents import approved_links
    from app.authz.moldy_links import attached

    selected: dict[str, str] = {}
    for item in items:
        if item["kind"] != "skill" or item["id"] in selected:
            continue
        key = UUID(item["id"])
        link = await db.scalar(
            select(AgentSkillLink).filter_by(agent_id=run.agent_id, skill_id=key)
        )
        if link:
            if await approved_links(db, ctx, [link]) or await attached(db, ctx, link, "skill"):
                continue
            raise stale_context()
        skill = await db.scalar(
            select(Skill).where(private_scope_predicate(Skill, ctx), Skill.id == key)
        )
        if (
            not skill
            or skill.kind != "text"
            or skill.execution_profile
            or not settings.conversation_gate_web_enabled
        ):
            raise conversation_not_found()
        selected[str(key)] = await version(db, ctx, "skill", key)
    return selected


async def instructions(db: AsyncSession, fence: RunFence) -> list[str]:
    from app.authz.execution_access import Pins
    from app.conversation_gate.ingress import inspect_text
    from app.conversation_gate.policy import read_private_text_policy
    from app.services.moldy_selections import selected
    from app.skills.execution import execution_plans
    from app.skills.intake import evidence

    ctx = fence.tenant
    actor, _, _ = await execution_plans.authorize(db, fence, "read")
    run = await lock_run_fence(db, fence)
    meta = run.metadata_json or {}
    if not (
        meta.get("moldy_platform_read")
        and run.agent_id == actor.actor_agent_id
        and fence.contract_version == 1
        and not fence.result_notice
        and meta.get("moldy_selection_input") == fence.turn_input_id
        and fence.turn_input_id
    ):
        raise conversation_not_found()
    queue_id = UUID(meta["moldy_selection_input"])
    from app.schemas.moldy import MainContext
    from app.services.moldy_context import resolve_main_target
    from app.services.moldy_forks import origin_of

    origin = origin_of(run)
    if origin:
        await resolve_main_target(
            db, ctx, run.conversation_id, MainContext.model_validate(meta["moldy_platform_read"])
        )
    choices = await selected(db, ctx, run.conversation_id, queue_id, receipt=origin)
    expected = meta.get("moldy_turn_instructions")
    if not expected or expected != await pins(db, ctx, run, choices):
        raise stale_context()
    policy = await read_private_text_policy(db, ctx.tenant_id)
    result = []
    total = 0
    for key in expected:
        skill = await db.scalar(
            select(Skill)
            .where(private_scope_predicate(Skill, ctx), Skill.id == UUID(key))
            .execution_options(populate_existing=True)
        )
        if (
            not skill
            or skill.kind != "text"
            or skill.execution_profile
            or skill.credential_requirements
        ):
            raise conversation_not_found()
        proof = await evidence.verify(db, ctx, skill, required=True)
        files = await evidence.read_verified_files(db, ctx, skill)
        if not proof or not files or set(files) != {"SKILL.md"}:
            raise conversation_not_found()
        data = files["SKILL.md"]
        total += len(data)
        if len(data) > 32768 or total > 131072:
            raise stale_context()
        decision = await evidence.check_skill_access(
            db,
            actor.participant_id,
            "model",
            Pins(ctx, fence.credentials),
            skill.id,
            proof,
            proof.execution_tree_hash,
        )
        if not decision.allowed:
            raise conversation_not_found()
        text = data.decode("utf-8")
        if (
            await inspect_text(policy, text) != text
            or await inspect_text(policy, text, direction="egress") != text
        ):
            raise stale_context()
        result.append(text)
    if expected != await pins(db, ctx, run, choices) or policy != await read_private_text_policy(
        db, ctx.tenant_id
    ):
        raise stale_context()
    await lock_run_fence(db, fence)
    return result
