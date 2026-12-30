"""Load verified personal text instructions for a single selected main input."""

from collections.abc import Collection
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.moldy_links import version
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.skill import AgentSkillLink, Skill
from app.services.moldy_context import stale_context

if TYPE_CHECKING:
    from app.skills.intake.evidence import Evidence

TURN_KEYS = (
    "moldy_selection_input",
    "moldy_fork_question",
    "moldy_turn_instructions",
    "moldy_turn_references",
)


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


async def _text(
    db: AsyncSession, ctx: OrgContext, policy: GatePolicy, key: str
) -> "tuple[str, Evidence]":
    from app.conversation_gate.ingress import inspect_text
    from app.skills.intake import evidence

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
    if len(data) > 32768:
        raise stale_context()
    text = data.decode("utf-8")
    if (
        await inspect_text(policy, text) != text
        or await inspect_text(policy, text, direction="egress") != text
    ):
        raise stale_context()
    return text, proof


async def _verified_text(
    db: AsyncSession, fence: RunFence, reader: UUID, policy: GatePolicy, key: str
) -> str:
    from app.authz.execution_access import Pins
    from app.skills.intake import evidence

    text, proof = await _text(db, fence.tenant, policy, key)
    decision = await evidence.check_skill_access(
        db,
        reader,
        "model",
        Pins(fence.tenant, fence.credentials),
        UUID(key),
        proof,
        proof.execution_tree_hash,
    )
    if not decision.allowed:
        raise conversation_not_found()
    return text


def _fits(texts: list[str]) -> bool:
    return sum(len(text.encode()) for text in texts) <= 131072


async def instructions(db: AsyncSession, fence: RunFence) -> list[str]:
    from app.conversation_gate.policy import read_private_text_policy
    from app.services.moldy_selections import selected
    from app.skills.execution import execution_plans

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
    result = [
        await _verified_text(db, fence, actor.participant_id, policy, key) for key in expected
    ]
    if not _fits(result):
        raise stale_context()
    if expected != await pins(db, ctx, run, choices) or policy != await read_private_text_policy(
        db, ctx.tenant_id
    ):
        raise stale_context()
    await lock_run_fence(db, fence)
    return result


async def earlier_turns(
    db: AsyncSession, fence: RunFence, questions: Collection[str]
) -> list[dict]:
    """What the other runs of this chat, by the same agent, recorded about these questions."""
    agent = select(ConversationRun.agent_id).where(ConversationRun.id == fence.run_id)
    kept = ConversationRun.metadata_json
    rows = await db.execute(
        select(*(kept[key].label(key) for key in TURN_KEYS))
        .where(
            private_scope_predicate(ConversationRun, fence.tenant),
            ConversationRun.conversation_id == fence.conversation_id,
            ConversationRun.agent_id == agent.scalar_subquery(),
            ConversationRun.run_source == "CHAT",
            ConversationRun.id != fence.run_id,
            or_(
                kept["moldy_fork_question"].as_string().in_(questions),
                kept["moldy_selection_input"].as_string().in_(questions),
                kept[("moldy_turn_references", "input_id")].as_string().in_(questions),
            ),
        )
        .order_by(ConversationRun.created_at)
    )
    return [dict(row) for row in rows.mappings()]


async def _unchanged_text(
    db: AsyncSession, ctx: OrgContext, policy: GatePolicy, key: str, expected: str
) -> str | None:
    try:
        text, _ = await _text(db, ctx, policy, key)
        return text if await version(db, ctx, "skill", UUID(key)) == expected else None
    except AppError as exc:
        if exc.status >= 500:
            raise
    except UnicodeError:
        pass
    return None


async def earlier(db: AsyncSession, fence: RunFence, turns: list[dict]) -> dict[str, list[str]]:
    """Give each earlier question the skills it was sent with, unless they changed since."""
    from app.conversation_gate.policy import read_private_text_policy

    chosen = {
        meta["moldy_fork_question"] or meta["moldy_selection_input"]: pinned
        for meta in turns
        if meta["moldy_selection_input"] and (pinned := meta["moldy_turn_instructions"])
    }
    if fence.turn_input_id:
        chosen.pop(fence.turn_message_id or fence.turn_input_id, None)
    if not chosen or not settings.conversation_gate_web_enabled:
        return {}
    policy = await read_private_text_policy(db, fence.tenant.tenant_id)
    readable = {
        pin: await _unchanged_text(db, fence.tenant, policy, *pin)
        for pin in dict.fromkeys(pin for pinned in chosen.values() for pin in pinned.items())
    }
    placed: dict[str, list[str]] = {}
    for question, pinned in chosen.items():
        texts = [text for pin in pinned.items() if (text := readable[pin]) is not None]
        if texts and _fits(texts):
            placed[question] = texts
    return placed
