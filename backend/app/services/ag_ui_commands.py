"""Transactional AG-UI command identities and read-only public/physical run lookups."""

from __future__ import annotations

import hmac
from collections.abc import Collection
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import Nullable, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.emergency import refuse_run
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import can_read_conversation_run_id, load_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import ExecutionTransactionProof, live_proof
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.decisions import GateReason, GateRejected
from app.error_codes import conversation_not_found
from app.exceptions import AppError, ConflictError, ValidationError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.ag_ui_command_receipt import AgUiCommandReceipt as Receipt
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services.ag_ui_canceled_claims import canceled_claim_identities, canceled_input_candidates
from app.services.ag_ui_request_digest import SHA256_VERSION, receipt_digests
from app.services.chat.chat_execution_preparation import require_executable_conversation
from app.services.conversation_run_service import get_run_for_user

PROJECTION_VERSION = "1"


@dataclass(frozen=True, slots=True)
class AgUiRunBinding:
    public_run_id: str
    run_id: UUID | None
    input_id: UUID | None
    input_status: str | None
    position: int | None
    projection_version: str = PROJECTION_VERSION
    checkpoint_id: str | None = None
    parent_public_run_id: str | None = None
    revision: int | None = None
    protected_edit: bool = False


@dataclass(frozen=True, slots=True)
class CommandAdmission:
    conversation_id: UUID
    public_run_id: str
    request_digest: str
    existing: AgUiRunBinding | None
    context: OrgContext = field(repr=False)
    proof: ExecutionTransactionProof = field(repr=False)
    request_digest_version: str = SHA256_VERSION


def _bindings(
    context: OrgContext, conversation_id: UUID
) -> Select[tuple[Receipt, UUID | None, str | None, int | None, int | None, bool]]:
    queued = ConversationRunInput
    physical = ConversationRun
    return (
        select(
            Receipt,
            Nullable(physical.id),
            Nullable(queued.status),
            Nullable(queued.position),
            Nullable(queued.revision),
            queued.claimed_at.is_not(None),
        )
        .outerjoin(
            queued,
            and_(
                queued.id == Receipt.input_id,
                queued.conversation_id == Receipt.conversation_id,
                owned_input_predicate(context),
            ),
        )
        .outerjoin(
            physical,
            and_(
                physical.id == func.coalesce(Receipt.run_id, queued.run_id),
                physical.conversation_id == Receipt.conversation_id,
                private_scope_predicate(physical, context),
            ),
        )
        .where(
            Receipt.conversation_id == conversation_id,
            private_scope_predicate(Receipt, context),
            or_(
                and_(Receipt.run_id.is_not(None), physical.id.is_not(None)),
                and_(
                    queued.id.is_not(None),
                    or_(queued.run_id.is_(None), physical.id.is_not(None)),
                ),
            ),
        )
        .execution_options(autoflush=False)
    )


async def _readable_conversation(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> Conversation | None:
    try:
        return await load_private_conversation(db, conversation_id, context)
    except AppError as exc:
        if exc.status in {403, 404}:
            return None
        raise


async def _binding(
    db: AsyncSession, context: OrgContext, conversation: Conversation, public_run_id: str
) -> AgUiRunBinding | None:
    stmt = (
        _bindings(context, conversation.id)
        .add_columns(
            and_(
                ConversationRun.source == "edit",
                ConversationRun.metadata_json[ADMISSION_METADATA_KEY]["surface"].as_string()
                == "web_chat",
            )
        )
        .where(Receipt.public_run_id == public_run_id)
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    receipt, run_id, status, position, revision, was_claimed, protected_edit = row
    if run_id is None and was_claimed and status == "canceled" and receipt.input_id is not None:
        history = await canceled_claim_identities(db, context, conversation.id, (receipt.input_id,))
        run_id = next(iter(history), None)
    if not await can_read_conversation_run_id(db, conversation, run_id, context):
        return None
    return AgUiRunBinding(
        public_run_id=receipt.public_run_id,
        run_id=run_id,
        input_id=receipt.input_id,
        input_status=status,
        position=position,
        projection_version=receipt.projection_version,
        checkpoint_id=receipt.checkpoint_id,
        parent_public_run_id=receipt.parent_public_run_id,
        revision=revision,
        protected_edit=bool(protected_edit),
    )


async def load_run_binding(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, public_run_id: str
) -> AgUiRunBinding | None:
    """Resolve the customer's run identifier without preparing or changing a run."""
    conversation = await _readable_conversation(db, context, conversation_id)
    if conversation is None:
        return None
    return await _binding(db, context, conversation, public_run_id)


async def load_snapshot_bound_runs(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_ids: Collection[UUID]
) -> dict[UUID, AgUiRunBinding]:
    """Batch directly bound receipts for runs of an already authorized root conversation."""
    if not run_ids:
        return {}
    rows = await db.execute(
        _bindings(context, conversation_id).where(ConversationRun.id.in_(run_ids))
    )
    bindings = {}
    ambiguous = set()
    for receipt, physical_id, status, position, revision, _ in rows:
        if physical_id is None:
            continue
        if physical_id in bindings:
            ambiguous.add(physical_id)
        bindings[physical_id] = AgUiRunBinding(
            public_run_id=receipt.public_run_id,
            run_id=physical_id,
            input_id=receipt.input_id,
            input_status=status,
            position=position,
            projection_version=receipt.projection_version,
            checkpoint_id=receipt.checkpoint_id,
            parent_public_run_id=receipt.parent_public_run_id,
            revision=revision,
        )
    return {key: value for key, value in bindings.items() if key not in ambiguous}


async def load_run_identities(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_ids: Collection[UUID]
) -> dict[UUID, tuple[str, str | None]]:
    """Resolve public IDs and their admission checkpoints for a page of physical runs."""
    if not run_ids:
        return {}
    conversation = await _readable_conversation(db, context, conversation_id)
    if conversation is None:
        return {}
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        from app.services.independent_job_runs import readable_independent_child_run_ids

        run_ids = await readable_independent_child_run_ids(
            db, conversation_id=conversation_id, run_ids=run_ids, context=context
        )
        if not run_ids:
            return {}
    stmt = (
        _bindings(context, conversation.id)
        .with_only_columns(
            ConversationRun.id,
            Receipt.public_run_id,
            Receipt.checkpoint_id,
            maintain_column_froms=True,
        )
        .where(ConversationRun.id.in_(set(run_ids)))
    )
    result = {
        physical: (public, checkpoint) for physical, public, checkpoint in await db.execute(stmt)
    }
    missing = set(run_ids).difference(result)
    if missing:
        candidates = await canceled_input_candidates(db, context, conversation.id, missing)
        if candidates:
            history = await canceled_claim_identities(db, context, conversation.id, candidates)
            result.update(
                (physical, identity)
                for physical, identity in history.items()
                if physical in missing
            )
    return result


async def load_public_run_ids(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_ids: Collection[UUID]
) -> dict[UUID, str]:
    identities = await load_run_identities(db, context, conversation_id, run_ids)
    return {physical: public for physical, (public, _) in identities.items()}


async def load_public_run_id(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_id: UUID
) -> str | None:
    return (await load_public_run_ids(db, context, conversation_id, (run_id,))).get(run_id)


async def has_command_receipt(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, public_run_id: str
) -> bool:
    """A scope-bound retry hint. Only locked admission may return the existing binding."""
    return bool(
        await db.scalar(
            select(
                select(Receipt.public_run_id)
                .where(
                    Receipt.conversation_id == conversation_id,
                    Receipt.public_run_id == public_run_id,
                    private_scope_predicate(Receipt, context),
                )
                .exists()
            ).execution_options(autoflush=False)
        )
    )


async def find_or_reserve(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    public_run_id: str,
    request_digest: str,
    *,
    prohibit_original: bool = False,
    replay_only: bool = False,
) -> CommandAdmission:
    """Hold the normal execution locks until acceptance and binding commit together."""
    if not 1 <= len(public_run_id) <= 200 or "\x00" in public_run_id:
        raise ValidationError("AG_UI_INVALID_RUN_ID", "Invalid public run identifier")
    digests = receipt_digests(
        context.tenant_id, request_digest, prohibit_original=prohibit_original
    )
    agent_id = await require_executable_conversation(
        db, conversation_id, context, receipt_id=public_run_id
    )
    await require_agent_run(context, agent_id)
    proof = live_proof(db)
    if proof is None or not proof.covers_conversation(conversation_id):
        raise RuntimeError("Command admission requires the conversation execution lock")
    conversation = await _readable_conversation(db, context, conversation_id)
    if conversation is None:
        raise conversation_not_found()
    existing = None
    stored = (
        await db.execute(
            select(Receipt.request_digest_version, Receipt.request_digest).where(
                Receipt.conversation_id == conversation_id,
                Receipt.public_run_id == public_run_id,
                private_scope_predicate(Receipt, context),
            )
        )
    ).one_or_none()
    if stored is not None:
        existing = await _binding(db, context, conversation, public_run_id)
        if existing is None:
            raise conversation_not_found()
        version, digest = digests.select(stored.request_digest_version)
        if not hmac.compare_digest(stored.request_digest, digest):
            raise ConflictError("AG_UI_RUN_ID_CONFLICT", "The run ID belongs to another request")
    else:
        if replay_only:
            raise GateRejected(GateReason.STALE_POLICY)
        version, digest = digests.select(None)
        await refuse_run(db, tenant_id=context.tenant_id, agent_id=agent_id)
        try:
            native_id = UUID(public_run_id)
        except ValueError:
            native_id = None
        if native_id is not None:
            legacy = await get_run_for_user(
                db, conversation_id=conversation.id, run_id=native_id, context=context
            )
            if legacy is not None and await can_read_conversation_run_id(
                db, conversation, native_id, context
            ):
                raise ConflictError("AG_UI_RUN_ID_CONFLICT", "The run ID is already in use")
    return CommandAdmission(
        conversation_id, public_run_id, digest, existing, context, proof, version
    )


async def bind_command(
    db: AsyncSession,
    admission: CommandAdmission,
    *,
    run_id: UUID | None = None,
    input_id: UUID | None = None,
    checkpoint_id: str | None = None,
    parent_public_run_id: str | None = None,
    delivery_encrypted: str | None = None,
) -> AgUiRunBinding:
    """Bind the accepted input or physical run before its owning transaction commits."""
    admission.proof.require_live(db)
    if admission.existing is not None:
        raise ValueError("This public run is already bound")
    if (input_id is None) == (run_id is None) or (
        delivery_encrypted is not None and run_id is None
    ):
        raise ValueError("Exactly one accepted target is required; only runs can carry delivery")
    context = admission.context
    conversation = await _readable_conversation(db, context, admission.conversation_id)
    if conversation is None:
        raise conversation_not_found()
    physical_id = run_id
    status = None
    if physical_id is not None:
        status = await db.scalar(
            select(ConversationRun.status).where(
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == conversation.id,
                private_scope_predicate(ConversationRun, context),
            )
        )
        if status is None:
            raise conversation_not_found()
    else:
        queued = (
            await db.execute(
                select(ConversationRunInput.run_id).where(
                    ConversationRunInput.id == input_id,
                    ConversationRunInput.conversation_id == conversation.id,
                    owned_input_predicate(context),
                )
            )
        ).one_or_none()
        if queued is None:
            raise conversation_not_found()
        physical_id = queued[0]
    if not await can_read_conversation_run_id(db, conversation, physical_id, context):
        raise conversation_not_found()
    targets = []
    if input_id is not None:
        targets.append(Receipt.input_id == input_id)
    if physical_id is not None:
        targets.append(ConversationRun.id == physical_id)
    already_bound = (
        _bindings(context, conversation.id)
        .with_only_columns(Receipt.public_run_id, maintain_column_froms=True)
        .where(or_(*targets))
    )
    bound_id = await db.scalar(already_bound)
    if bound_id is None and run_id is not None and status == "canceled":
        bound_id = await load_public_run_id(db, context, conversation.id, run_id)
    if bound_id is not None:
        raise ConflictError("AG_UI_TARGET_ALREADY_BOUND", "The target already has a public run ID")
    db.add(
        Receipt(
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            user_id=context.user_id,
            conversation_id=conversation.id,
            public_run_id=admission.public_run_id,
            request_digest=admission.request_digest,
            request_digest_version=admission.request_digest_version,
            run_id=run_id,
            input_id=input_id,
            projection_version=PROJECTION_VERSION,
            checkpoint_id=checkpoint_id,
            parent_public_run_id=parent_public_run_id,
            delivery_encrypted=delivery_encrypted,
        )
    )
    await db.flush()
    binding = await _binding(db, context, conversation, admission.public_run_id)
    if binding is None:
        raise conversation_not_found()
    return binding
