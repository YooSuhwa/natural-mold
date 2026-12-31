from dataclasses import dataclass
from typing import cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.moldy_access import Action, Mode, intersect, require_action
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyProfile
from app.models.moldy_access import AccessInput, AccessPreference, AccessSession
from app.services import moldy_access_state as state
from app.services.conversation_resume_types import ResumePayload
from app.services.moldy_context import is_main_execution, stale_context

KEY = "moldy_access_v1"


class Ceiling(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    preference: UUID | None = None
    epoch: int = Field(default=0, ge=0, strict=True)
    mode: Mode = "standard"
    input_id: UUID | None = None

    def restricted(self, pref: AccessPreference | None) -> bool:
        if self.preference and (not pref or pref.id != self.preference):
            raise stale_context()
        return self.mode == "read_only" or bool(
            pref and (pref.preferred == "read_only" or pref.read_epoch != self.epoch)
        )


def ceiling(run: ConversationRun) -> Ceiling:
    meta = run.metadata_json or {}
    if KEY not in meta:
        return Ceiling()
    try:
        result = Ceiling.model_validate(meta[KEY])
    except ValidationError:
        raise stale_context() from None
    if result.mode == "full" and not (result.preference and result.input_id):
        raise stale_context()
    return result


async def _input(db: AsyncSession, ctx: OrgContext, input_id: UUID) -> AccessInput | None:
    return await db.scalar(
        select(AccessInput)
        .where(private_scope_predicate(AccessInput, ctx), AccessInput.input_id == input_id)
        .execution_options(populate_existing=True)
    )


def from_input(row: AccessInput | None) -> Ceiling:
    if not row:
        return Ceiling()
    return Ceiling(
        preference=row.preference_id,
        mode=cast(Mode, row.effective),
        epoch=row.read_epoch,
        input_id=row.input_id,
    )


@dataclass(frozen=True, slots=True)
class Admission:
    current: state.Snapshot
    pref: AccessPreference
    mode: Mode

    def bind(self, db: AsyncSession, ctx: OrgContext, input_id: UUID) -> None:
        from app.services.moldy_sessions import owner

        grant = self.current.grant
        db.add(
            AccessInput(
                **owner(ctx),
                input_id=input_id,
                preference_id=self.pref.id,
                effective=self.mode,
                revision=self.current.view.revision,
                read_epoch=self.pref.read_epoch,
                grant_id=grant.id if grant and self.mode == "full" else None,
                policy_digest=self.current.policy.digest,
                scope_digest=self.current.policy.scope,
            )
        )

    def branch(self, origin: ConversationRun, *, attachments: bool) -> Ceiling:
        mode: Mode = (
            "read_only"
            if self.mode == "read_only" or ceiling(origin).restricted(self.pref)
            else "standard"
        )
        if attachments:
            require_action(mode, "upload")
        return Ceiling(preference=self.pref.id, epoch=self.pref.read_epoch, mode=mode)


async def _profile(db: AsyncSession, ctx: OrgContext, conversation_id: UUID) -> MoldyProfile:
    from app.models.moldy import MoldyContext

    profile = await db.scalar(
        select(MoldyProfile)
        .join(MoldyContext, MoldyContext.profile_id == MoldyProfile.id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            MoldyContext.execution_conversation_id == conversation_id,
            MoldyContext.purpose == "main",
            MoldyContext.active.is_(True),
            MoldyContext.main_generation == MoldyProfile.main_generation,
            MoldyContext.main_conversation_id == MoldyProfile.main_conversation_id,
            MoldyProfile.provision_state == "ready",
        )
        .execution_options(populate_existing=True)
    )
    if not profile:
        raise conversation_not_found()
    return profile


async def admit(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    login_id: UUID | None,
    revision: str | None,
    *,
    attachments: bool,
    retry: UUID | None,
    internal: bool = False,
) -> Admission:
    from app.services.moldy_sessions import address_for

    profile = await _profile(db, ctx, conversation_id)
    current = await state.snapshot(
        db, ctx, profile, await address_for(db, ctx, profile), login_id, create=True, lock=True
    )
    if not current.policy.valid or current.preference is None:
        raise state.unavailable()
    pref = current.preference
    if revision is not None:
        current.check(revision)
    elif current.grant and not internal:
        raise state.changed()
    mode = current.view.effective
    if internal or not revision:
        mode = "read_only" if mode == "read_only" else "standard"
    if retry:
        source = await _input(db, ctx, retry)
        original = from_input(source)
        mode = intersect(
            "read_only" if original.restricted(pref) else original.mode,
            mode,
            same_grant=False,
        )
    if attachments:
        require_action(mode, "upload")
    return Admission(current, pref, mode)


async def pin(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, parent: ConversationRun | None
) -> None:
    meta = run.metadata_json or {}
    if parent is not None:
        bound = ceiling(parent)
    elif run.source == "chat":
        value = meta.get("queue_input_id")
        bound = from_input(await _input(db, ctx, UUID(str(value))) if value else None)
    else:
        bound = ceiling(run)
    run.metadata_json = {**meta, KEY: bound.model_dump(mode="json")}


async def require_main_action(
    db: AsyncSession,
    ctx: OrgContext,
    action: Action,
    *,
    run: ConversationRun | None = None,
    lock: bool = True,
) -> None:
    from app.services.moldy_sessions import profile_for

    profile = await _profile(db, ctx, run.conversation_id) if run else await profile_for(db, ctx)
    if not profile or not profile.main_conversation_id:
        raise conversation_not_found()
    pref = await state.preference(db, ctx, profile, lock=lock)
    if run is not None and ceiling(run).restricted(pref) or pref and pref.preferred == "read_only":
        require_action("read_only", action)


async def guard_resume(
    db: AsyncSession, ctx: OrgContext, parent: ConversationRun, payload: ResumePayload
) -> None:
    if KEY not in (parent.metadata_json or {}) and not await is_main_execution(
        db, ctx, parent.conversation_id
    ):
        return
    for entry in payload.submitted:
        if not isinstance(entry.response, dict):
            continue
        decisions = entry.response.get(
            "decisions", [entry.response] if entry.response.get("type") == "respond" else []
        )
        if any(
            not isinstance(item, dict)
            or not (
                item.get("type") == "reject"
                or (item.get("type") == "respond" and item.get("message") in ("skip", "cancel"))
            )
            for item in decisions
        ):
            await require_main_action(db, ctx, "approve", run=parent)
            return


async def continued(db: AsyncSession, run: ConversationRun) -> Ceiling | None:
    """What a run that no question started may do at most; ``None`` when nothing was asked yet.

    An instruction keeps the access of the run it was written to. The others keep that of the
    last question, which the notice of a result is not.
    """
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.conversation_run_steer import ConversationRunSteer

    before = await db.scalar(
        select(ConversationRun)
        .join(ConversationRunSteer, ConversationRunSteer.run_id == ConversationRun.id)
        .join(ConversationRunInput, ConversationRunInput.id == ConversationRunSteer.queued_input_id)
        .where(ConversationRunInput.run_id.in_((run.id, run.parent_run_id)))
    )
    if before is None or ceiling(before).preference is None:
        before = await db.scalar(
            select(ConversationRun)
            .where(
                ConversationRun.conversation_id == run.conversation_id,
                ConversationRun.execution_contract_version.is_not(None),
                ConversationRun.metadata_json["moldy_result_notice"].as_string().is_(None),
            )
            .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
            .limit(1)
        )
    if before is None:
        return None
    bound = ceiling(before)
    return Ceiling(
        preference=bound.preference,
        epoch=bound.epoch,
        mode="read_only" if bound.mode == "read_only" else "standard",
    )


@dataclass(frozen=True, slots=True)
class Live:
    mode: Mode
    pref: AccessPreference | None
    accepted: AccessInput | None
    policy: state.Policy | None


async def live(
    db: AsyncSession,
    ctx: OrgContext,
    run: ConversationRun,
    *,
    lock: bool = False,
    draft: bool = False,
) -> Live:
    from app.services.moldy_sessions import address_for

    profile = await _profile(db, ctx, run.conversation_id)
    if run.agent_id != profile.agent_id or (run.user_id, run.org_id, run.tenant_id) != (
        ctx.user_id,
        ctx.org_id,
        ctx.tenant_id,
    ):
        raise conversation_not_found()
    bound = ceiling(run)
    pref = await state.preference(db, ctx, profile, lock=lock)
    if bound.restricted(pref):
        return Live("read_only", pref, None, None)
    if not draft and bound.mode != "full":
        return Live("standard", pref, None, None)
    row = await _input(db, ctx, bound.input_id) if bound.input_id else None
    if not row or from_input(row) != bound or not pref:
        if draft:
            raise stale_context()
        return Live("standard", pref, None, None)
    login_id = None
    if row.grant_id and draft_mode(run) == "full" and await untouched(db, ctx, run, row.input_id):
        login_id = await db.scalar(
            select(AccessSession.login_id).where(
                private_scope_predicate(AccessSession, ctx),
                AccessSession.id == row.grant_id,
                AccessSession.preference_id == pref.id,
            )
        )
    current = await state.snapshot(
        db, ctx, profile, await address_for(db, ctx, profile), login_id, lock=lock
    )
    if not current.policy.valid:
        raise state.unavailable()
    mode = intersect(
        bound.mode,
        current.view.effective,
        same_grant=bool(
            current.grant
            and current.grant.id == row.grant_id
            and current.policy.digest == row.policy_digest
            and current.policy.scope == row.scope_digest
        ),
    )
    return Live(mode, pref, row, current.policy)


async def require_transfer(
    db: AsyncSession, ctx: OrgContext, input_id: UUID, run: ConversationRun
) -> None:
    profile = await _profile(db, ctx, run.conversation_id)
    pref = await state.preference(db, ctx, profile, lock=True)
    source = from_input(await _input(db, ctx, input_id))
    if source.restricted(pref) and not ceiling(run).restricted(pref):
        require_action("read_only", "update")


async def require_upload(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    login_id: UUID | None,
    revision: str | None,
) -> None:
    from app.authz.conversation_agent_checks import require_agent_run
    from app.authz.organization_execution_gateway import acquire_execution_proof
    from app.feature_settings import MOLDY_MAIN, effective_setting

    profile = await _profile(db, ctx, conversation_id)
    await require_agent_run(ctx, profile.agent_id)
    await acquire_execution_proof(
        db, ctx, root_agent_id=profile.agent_id, conversation_ids=(conversation_id,)
    )
    if not (await effective_setting(db, MOLDY_MAIN, ctx)).value:
        raise conversation_not_found()
    await admit(db, ctx, conversation_id, login_id, revision, attachments=True, retry=None)


async def untouched(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, input_id: UUID
) -> bool:
    from app.authz.conversation_input_scope import owned_input_predicate
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.conversation_run_steer import ConversationRunSteer

    return bool(
        await db.scalar(
            select(ConversationRunInput.id).where(
                owned_input_predicate(ctx),
                ConversationRunInput.conversation_id == run.conversation_id,
                ConversationRunInput.id == input_id,
                ConversationRunInput.run_id == run.id,
                ConversationRunInput.status == "claimed",
                ConversationRunInput.web_change_id.is_(None),
                ~select(ConversationRunSteer.id)
                .where(
                    private_scope_predicate(ConversationRunSteer, ctx),
                    ConversationRunSteer.run_id == run.id,
                )
                .exists(),
            )
        )
    )


def draft_mode(run: ConversationRun) -> Mode | None:
    meta = run.metadata_json or {}
    if (
        KEY not in meta
        or not meta.get("moldy_platform_read")
        or meta.get("moldy_main_tools_v1") is not True
        or meta.get("inbox_source")
        or meta.get("moldy_result_notice")
        or meta.get("moldy_retry_origin")
        or meta.get("moldy_fork_origin")
        or run.run_source != "CHAT"
        or run.source not in ("chat", "resume")
        or run.execution_contract_version != 1
    ):
        return None
    bound = ceiling(run)
    if not bound.input_id or bound.mode == "read_only":
        return None
    if run.source == "resume":
        return "standard" if run.parent_run_id else None
    if run.parent_run_id or meta.get("queue_input_id") != str(bound.input_id):
        return None
    return bound.mode
