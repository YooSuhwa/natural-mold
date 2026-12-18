"""Admission and lineage inside the existing conversation acceptance transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.authz.organization_execution_proof import ExecutionTransactionProof, live_proof
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Continuation, ExecutionRequest, Participant
from app.tenancy.limit_usage import company_timezone, load_tenant

from .identity import ContractError, Origin, Scope, verify_input


@dataclass(frozen=True, slots=True)
class Accepted:
    request: ExecutionRequest
    created: bool

    @property
    def request_id(self) -> UUID:
        return self.request.request_id


@dataclass(frozen=True, slots=True)
class Resume:
    kind: str
    target_run_id: UUID
    decisions: tuple[str, ...]
    revision: int
    wait_ref: str


def validate_origin(db: AsyncSession, origin: Origin, proof: ExecutionTransactionProof) -> str:
    proof.require_live(db)
    ctx = proof.scope
    if (
        Scope(ctx.tenant_id, ctx.org_id) != origin.scope
        or origin.caller != ctx.user_id
        or not proof.covers_conversation(origin.target)
        or ctx.room_execution
    ):
        raise ContractError("scope_mismatch")
    return origin.key()


async def accept(
    db: AsyncSession,
    origin: Origin,
    proof: ExecutionTransactionProof,
    input_digest: dict[str, str],
    *,
    config_digest: str,
    input_id: UUID | None = None,
    deadline: datetime | None = None,
) -> Accepted:
    origin.scope.require_active()
    key = validate_origin(db, origin, proof)
    ctx = proof.scope
    matching = await db.scalar(
        select(ExecutionRequest)
        .filter_by(**origin.scope.columns(), accept_key=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if matching:
        verify_input(matching.digest_key_version, matching.input_digest, input_digest)
        return Accepted(matching, False)
    if not input_digest:
        raise ContractError("unsupported")
    version, value = next(iter(input_digest.items()))
    tenant = await load_tenant(db, ctx.tenant_id)
    if not tenant:
        raise ContractError("denied")
    now = datetime.now(UTC)
    row = ExecutionRequest(
        **origin.scope.columns(),
        source_kind=origin.kind,
        source_id=origin.source_id,
        revision=origin.revision,
        caller_user_id=origin.caller,
        target_id=origin.target,
        conversation_id=origin.target,
        input_id=input_id,
        accept_key=key,
        input_digest=value,
        digest_key_version=version,
        config_digest=config_digest,
        origin_request_id=origin.origin_request_id,
        accepted_at=now,
        deadline=deadline or now + timedelta(days=30),
        timezone=company_timezone(tenant.settings).key,
    )
    db.add(row)
    await db.flush()
    return Accepted(row, True)


async def consume(
    db: AsyncSession, request: ExecutionRequest, resume: Resume, run_id: UUID
) -> UUID:
    if not resume.decisions or resume.revision != request.revision:
        raise ContractError("stale")
    fields = Scope(request.tenant_id, request.org_id).columns()
    target = await db.scalar(
        select(Participant).filter_by(
            **fields,
            request_id=request.request_id,
            run_id=resume.target_run_id,
            parent_path_id=None,
        )
    )
    if not target:
        raise ContractError("scope_mismatch")
    existing = (
        await db.scalars(
            select(Continuation)
            .filter_by(
                **fields,
                request_id=request.request_id,
                wait_kind=resume.kind,
                wait_ref=resume.wait_ref,
                input_revision=resume.revision,
                target_run_id=resume.target_run_id,
            )
            .with_for_update()
        )
    ).all()
    by_ref = {c.decision_ref: c for c in existing}
    prior = {
        c.resumed_run_id for c in existing if c.consumed_at and c.decision_ref in resume.decisions
    }
    if prior:
        previous = next(iter(prior))
        if (
            not previous
            or len(prior) != 1
            or any(
                k not in by_ref or by_ref[k].resumed_run_id != previous for k in resume.decisions
            )
        ):
            raise ContractError("stale")
        return previous
    if request.state != "waiting":
        raise ContractError("stale")
    for decision in sorted(set(resume.decisions)):
        c = by_ref.get(decision)
        if not c or c.input_revision != request.revision:
            raise ContractError("stale")
        c.consumed_at = datetime.now(UTC)
        c.resumed_run_id = run_id
    request.state = "running"
    await db.flush()
    return run_id


async def bind_participant(
    db: AsyncSession, request_id: UUID, target: ConversationRun, *, resume_ref: Resume | None = None
) -> Participant:
    proof = live_proof(db)
    if (
        not proof
        or not proof.covers_conversation(target.conversation_id)
        or target.agent_id not in proof.agent_ids
    ):
        raise ContractError("denied")
    ctx = proof.scope
    Scope(ctx.tenant_id, ctx.org_id).require_active()
    fields = Scope(ctx.tenant_id, ctx.org_id).columns()
    req = await db.scalar(
        select(ExecutionRequest)
        .filter_by(
            **fields,
            request_id=request_id,
            conversation_id=target.conversation_id,
            caller_user_id=ctx.user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not req or (target.tenant_id, target.org_id, target.user_id) != (
        ctx.tenant_id,
        ctx.org_id,
        ctx.user_id,
    ):
        raise ContractError("scope_mismatch")
    if utc(req.deadline) <= datetime.now(UTC):
        raise ContractError("expired")
    if resume_ref:
        resolved = await consume(db, req, resume_ref, target.id)
    else:
        resolved = target.id
    prior = await db.scalar(
        select(Participant).filter_by(**fields, run_id=resolved, parent_path_id=None)
    )
    if prior:
        if prior.request_id != request_id:
            raise ContractError("scope_mismatch")
        return prior
    if not resume_ref:
        if req.root_run_id or req.state != "accepted":
            raise ContractError("stale")
        req.root_run_id = target.id
        req.state = "running"
    participants = (
        await db.scalars(
            select(ConversationRunAgent).where(ConversationRunAgent.run_id == target.id)
        )
    ).all()
    root = None
    for item in participants:
        if not all(
            (
                item.invoker_type,
                item.credential_subject_user_id,
                item.resource_owner_user_id,
                item.on_behalf_of_user_id,
            )
        ):
            raise ContractError("scope_mismatch")
        path = uuid5(req.request_id, str(item.agent_id_snapshot))
        parent = None if item.role == "root" else uuid5(req.request_id, str(item.path[-2]))
        person = Participant(
            **fields,
            request_id=req.request_id,
            run_id=target.id,
            path_id=path,
            parent_path_id=parent,
            actor_agent_id=item.agent_id_snapshot,
            run_source=target.run_source if parent is None else "SUBAGENT",
            invoker_type=item.invoker_type,
            caller_user_id=target.user_id,
            resource_owner_user_id=item.resource_owner_user_id,
            credential_subject_user_id=item.credential_subject_user_id,
            on_behalf_of_user_id=item.on_behalf_of_user_id,
            billing_scope="caller",
            policy_version=target.runtime_policy_hash or str(target.runtime_policy_version),
        )
        if resume_ref:
            previous = await db.scalar(
                select(Participant).filter_by(
                    **fields, request_id=request_id, path_id=path, run_id=resume_ref.target_run_id
                )
            )
            if not previous or any(
                getattr(previous, key) != getattr(person, key)
                for key in (
                    "parent_path_id",
                    "credential_subject_user_id",
                    "resource_owner_user_id",
                    "on_behalf_of_user_id",
                    "policy_version",
                    "invoker_type",
                )
            ):
                raise ContractError("stale")
        db.add(person)
        if parent is None:
            root = person
    if root is None:
        raise ContractError("scope_mismatch")
    from app.config import settings

    if resume_ref:
        original = await db.get(ConversationRun, req.root_run_id)
        if not original:
            raise ContractError("stale")
        mode = (original.metadata_json or {}).get("skill_policy_mode", "legacy")
    else:
        mode = "legacy"
        if target.run_source == "CHAT" and settings.skill_policy_mode != "legacy":
            from app.models.conversation import Conversation
            from app.models.organization import Tenant
            from app.services.company_execution_settings import skill_mode

            tenant = await db.get_one(Tenant, target.tenant_id)
            conversation = await db.get_one(Conversation, target.conversation_id)
            mode = skill_mode(tenant, conversation)
    if mode != "legacy":
        target.metadata_json = {**(target.metadata_json or {}), "skill_policy_mode": mode}
    from app.services.tool_request_plan import apply_tools

    await apply_tools(db, req, target)
    target.execution_contract_version = 1
    await db.flush()
    return root


async def request_for_run(db: AsyncSession, run_id: UUID) -> ExecutionRequest | None:
    return await db.scalar(
        select(ExecutionRequest)
        .join(Participant, Participant.request_id == ExecutionRequest.request_id)
        .where(Participant.run_id == run_id, Participant.parent_path_id.is_(None))
        .with_for_update(of=ExecutionRequest)
        .execution_options(populate_existing=True)
    )


async def transition(db: AsyncSession, run: ConversationRun) -> None:
    req = await request_for_run(db, run.id)
    if not req or req.state not in ("running", "waiting"):
        return
    if run.status == "interrupted":
        from app.team.parking import bind_interrupt

        parked = await bind_interrupt(db, run, req)
        req.state = "waiting"
        if parked and run.interrupt_id:
            await wait_for(db, req, "team_reply", str(run.id), run.interrupt_id, run.id)
        elif run.interrupt_id:
            await wait_for(db, req, "approval", str(run.id), run.interrupt_id, run.id)
    elif run.status in {"canceled", "failed", "stale", "completed"}:
        from app.team.lifecycle import close_request

        from .operations import cancel_plans

        if req.source_kind == "chat" and await db.scalar(
            select(ConversationRun.metadata_json["team_question_start"].as_string()).where(
                ConversationRun.id == run.id
            )
        ):
            from app.team.activation import retire

            await retire(db, run)
        await close_request(db, req.request_id, run.status, origin=req.origin_request_id)
        await cancel_plans(db, req.request_id)
        req.state = {"completed": "succeeded", "stale": "failed"}.get(run.status, run.status)


async def wait_for(
    db: AsyncSession, req: ExecutionRequest, kind: str, ref: str, decision: str, target: UUID
) -> None:
    fields = Scope(req.tenant_id, req.org_id).columns()
    existing = await db.scalar(
        select(Continuation).filter_by(
            **fields, wait_kind=kind, wait_ref=ref, decision_ref=decision
        )
    )
    if not existing:
        db.add(
            Continuation(
                **fields,
                request_id=req.request_id,
                wait_kind=kind,
                wait_ref=ref,
                decision_ref=decision,
                input_revision=req.revision,
                target_run_id=target,
            )
        )
    elif existing.request_id != req.request_id or existing.target_run_id != target:
        raise ContractError("scope_mismatch")
