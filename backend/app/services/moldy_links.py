"""Confirm an exact private main resource and update the existing delegation graph."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.emergency import refuse_run
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.moldy_links import links, version
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import read_private_text_policy
from app.error_codes import conversation_not_found
from app.models.moldy import MoldyConfirmation, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.agent import AgentUpdate
from app.schemas.moldy import LinkRecipient, LinkRequest, LinkView, SkillPair
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.agent_query_service import get_agent
from app.services.agent_update_service import update_agent
from app.services.moldy_candidates import exact_targets
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import owner, profile_for
from app.services.moldy_work_target import changed
from app.services.tenants.versioning import etag


async def _created_agent(db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: LinkRequest):
    from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD
    from app.schemas.builder import BuilderStatus
    from app.services.agent_access_views import authorized_agent
    from app.services.moldy_builder import projection

    query = projection(ctx, data.main.main_conversation_id, data.main.main_generation)
    row = (
        await db.execute(query.add_columns(MoldyStep.id).where(MoldyWork.id == data.build_work_id))
    ).first()
    if row is None:
        raise conversation_not_found()
    _, _, session, origin = row
    if session.status != BuilderStatus.COMPLETED or not session.agent_id:
        raise changed()
    agent = await get_agent(db, session.agent_id, ctx)
    if (
        not agent
        or agent.is_moldy_managed
        or agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD
        or agent.archived_at is not None
    ):
        raise conversation_not_found()
    await authorized_agent(db, authz, ctx, agent.id, "can_edit")
    return agent, origin


async def _recipient(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, recipient: LinkRecipient
):
    from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD
    from app.services.agent_access_views import authorized_agent

    await require_agent_run(ctx, recipient.id, authz=authz)
    agent = await authorized_agent(db, authz, ctx, recipient.id, "can_edit")
    if (
        agent.is_moldy_managed
        or agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD
        or agent.status != "active"
        or agent.archived_at
    ):
        raise conversation_not_found()
    return agent


async def latest_pair(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, cid: UUID, run_id: UUID
) -> SkillPair | None:
    from app.authz.conversation_input_scope import owned_input_predicate
    from app.config import settings
    from app.exceptions import AppError
    from app.models.conversation_run_input import ConversationRunInput as Entry
    from app.services.moldy_selections import OP, selected

    if not settings.conversation_gate_web_enabled:
        return None
    key = await db.scalar(
        select(Entry.id)
        .join(MoldyRequest, MoldyRequest.request_id == Entry.id)
        .where(
            owned_input_predicate(ctx),
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == OP,
            Entry.run_id == run_id,
            Entry.conversation_id == cid,
            Entry.status == "claimed",
        )
    )
    if not key:
        return None
    try:
        items = await selected(db, ctx, cid, key)
        if len(items) != 2 or {item["kind"] for item in items} != {"agent", "skill"}:
            return None
        named = {item["kind"]: item for item in items}
        person = named["agent"]
        skill = named["skill"]
        recipient = LinkRecipient(id=person["id"], revision=person["revision"])
        agent = await _recipient(db, ctx, authz, recipient)
        target = LinkRecipient(id=skill["id"], revision=skill["revision"])
        if any(link.skill_id == target.id for link in agent.skill_links):
            return None
        await version(db, ctx, "skill", target.id)
        return SkillPair(
            recipient=recipient, skill=target, agent_name=person["label"], skill_name=skill["label"]
        )
    except AppError:
        return None


async def change_link(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: LinkRequest
) -> LinkView:
    from app.config import settings

    if not settings.conversation_gate_web_enabled:
        raise changed()
    cid = data.conversation_id
    await resolve_main_target(db, ctx, cid, data.main)
    profile = await profile_for(db, ctx, lock=True)
    if not profile:
        raise conversation_not_found()
    agent = await get_agent(db, profile.agent_id, ctx)
    if not agent or not agent.is_moldy_managed or agent.runtime_policy != {"version": 1}:
        raise conversation_not_found()
    await require_agent_run(ctx, agent.id, authz=authz)
    origin = None
    if data.recipient:
        agent = await _recipient(db, ctx, authz, data.recipient)
    elif data.build_work_id:
        agent, origin = await _created_agent(db, ctx, authz, data)
        await require_agent_run(ctx, agent.id, authz=authz)
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=agent.id)
    key, kind = data.target_id, data.kind
    choices = await exact_targets(db, ctx, authz, {kind})
    target = choices.get((kind, key))
    if not target:
        raise conversation_not_found()
    if target.revision != data.revision:
        raise changed()
    definition = await version(db, ctx, kind, key)
    policy = await read_private_text_policy(db, ctx.tenant_id)
    name = await inspect_text(policy, target.label, direction="egress")
    linked_to = {}
    if origin or data.recipient:
        linked_to = {
            "agent_id": agent.id,
            "agent_name": await inspect_text(policy, agent.name, direction="egress"),
        }
    source = (
        await inspect_text(policy, target.subtitle[:180], direction="egress")
        if target.subtitle
        else None
    )
    if kind == "skill":
        if any(
            link.skill_id == key and (link.config or {}).get("moldy_default")
            for link in agent.skill_links
        ):
            raise changed()
        ids = [link.skill_id for link in agent.skill_links]
    else:
        ids = [link.mcp_tool_id for link in agent.mcp_tool_links]
    linked = key in ids
    action = "disconnect" if linked else "connect"
    original_version = etag(agent.updated_at)
    stamp = digest(
        [
            kind,
            str(key),
            str(agent.id),
            str(cid),
            data.main.model_dump(mode="json"),
            action,
            definition,
            policy.version,
            original_version,
            data.revision,
            name,
            source,
            *([str(data.build_work_id), str(origin)] if origin else []),
            *([data.recipient.revision, sorted(map(str, ids))] if data.recipient else []),
        ]
    )
    op = "link." + data.operation
    signature = digest(
        data.model_dump(
            mode="json",
            exclude=({"build_work_id"} if not origin else set())
            | ({"recipient"} if not data.recipient else set()),
        )
    )
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == op,
            MoldyRequest.request_id == data.request_id,
        )
    )
    if prior and prior.request_hash != signature:
        raise changed()
    if not prior and data.operation != "reject":
        from app.services.moldy_access_run import require_main_action

        await require_main_action(db, ctx, "link")
    if (
        data.recipient
        and (not prior or data.operation == "review")
        and agent.updated_at.isoformat() != data.recipient.revision
    ):
        raise changed()
    card_id = prior.target_id if prior else data.confirmation_id
    now = datetime.now(UTC)
    if card_id:
        row = (
            await db.execute(
                select(MoldyConfirmation, MoldyStep, MoldyWork)
                .join(MoldyStep, MoldyStep.id == MoldyConfirmation.step_id)
                .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
                .where(
                    private_scope_predicate(MoldyConfirmation, ctx),
                    private_scope_predicate(MoldyStep, ctx),
                    private_scope_predicate(MoldyWork, ctx),
                    MoldyConfirmation.id == card_id,
                    MoldyConfirmation.target_id == key,
                    MoldyStep.source_ref == agent.id,
                    MoldyStep.args_ref == key,
                    MoldyWork.operation == "link." + kind,
                    MoldyWork.conversation_id == data.main.main_conversation_id,
                    MoldyWork.main_generation == data.main.main_generation,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if not row:
            raise conversation_not_found()
        card, step, work = row
        if step.predecessor_id != origin:
            raise conversation_not_found()
        if step.target_version != definition or (step.policy_ref not in policy.accepted_versions()):
            raise changed()
        if prior and data.operation != "review":
            if data.recipient and step.args_hash != digest(
                [signature, original_version, sorted(map(str, ids))]
            ):
                raise changed()
            if step.state not in ("connected", "disconnected", "rejected") or (
                step.state != "rejected" and (step.state == "connected") != linked
            ):
                raise changed()
            return LinkView(
                confirmation_id=card.id,
                name=name,
                source=source,
                version=data.revision,
                state=step.state,
                **linked_to,
            )
        if card.change_hash != stamp or card.decision or card.expires_at.replace(tzinfo=UTC) <= now:
            raise changed()
    else:
        work = MoldyWork(
            **owner(ctx),
            conversation_id=data.main.main_conversation_id,
            main_generation=data.main.main_generation,
            execution_mode="link",
            operation="link." + kind,
            state="waiting",
        )
        db.add(work)
        await db.flush()
        step = MoldyStep(
            **owner(ctx),
            work_id=work.id,
            step_key=action,
            predecessor_id=origin,
            state="waiting",
            source_ref=agent.id,
            args_ref=key,
            target_version=definition,
            args_hash=stamp,
            policy_ref=policy.version,
        )
        db.add(step)
        await db.flush()
        card = MoldyConfirmation(
            id=uuid4(),
            **owner(ctx),
            step_id=step.id,
            target_id=key,
            revision=1,
            change_hash=stamp,
            expires_at=now + timedelta(minutes=10),
        )
        db.add(card)
        await db.flush()
    if not prior:
        if data.operation == "confirm":
            next_ids = [i for i in ids if i != key] if linked else [*ids, key]
            patch = (
                AgentUpdate(skill_ids=next_ids)
                if kind == "skill"
                else AgentUpdate(mcp_tool_ids=next_ids)
            )
            if origin:
                current, prior_step = await _created_agent(db, ctx, authz, data)
                if current.id != agent.id or prior_step != origin:
                    raise changed()
            if data.recipient:
                await _recipient(db, ctx, authz, data.recipient)
            agent = await update_agent(
                db, agent, patch, context=ctx, expected_version=original_version
            )
            if definition != await version(db, ctx, kind, key):
                raise changed()
            for old in await db.scalars(links(ctx, agent.id, kind, key).with_for_update()):
                old.state = "superseded"
            card.decision = action
            card.decided_at = now
            work.state = step.state = "disconnected" if linked else "connected"
        if data.operation == "reject":
            card.decision = "reject"
            card.decided_at = now
            work.state = step.state = "rejected"
        if data.recipient and data.operation != "review":
            step.args_hash = digest(
                [
                    signature,
                    etag(agent.updated_at),
                    sorted(str(link.skill_id) for link in agent.skill_links),
                ]
            )
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation=op,
                request_id=data.request_id,
                request_hash=signature,
                target_id=card.id,
                main_generation=data.main.main_generation,
            )
        )
        await resolve_main_target(db, ctx, cid, data.main)
        if policy != await read_private_text_policy(db, ctx.tenant_id):
            raise changed()
        await commit_and_apply(db, authz)
    return LinkView.model_validate(
        {
            "confirmation_id": card.id,
            **linked_to,
            "name": name,
            "source": source,
            "version": data.revision,
            "state": step.state if data.operation != "review" else action,
        }
    )
