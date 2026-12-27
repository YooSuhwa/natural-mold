from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import session_not_found
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.moldy import MoldyProfile, MoldyRequest, MoldyStep, MoldyWork


async def linked_work(
    db: AsyncSession, ctx: OrgContext, sid: UUID
) -> tuple[MoldyWork, MoldyStep] | None:
    wid = await db.scalar(
        select(MoldyRequest.target_id).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "agent.draft",
            MoldyRequest.execution_request_id == sid,
        )
    )
    if wid is None:
        return None
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise session_not_found()
    link = (
        await db.execute(
            select(MoldyWork, MoldyStep)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .join(MoldyProfile, MoldyProfile.main_conversation_id == MoldyWork.conversation_id)
            .where(
                private_scope_predicate(MoldyProfile, ctx),
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                MoldyWork.id == wid,
                MoldyWork.operation == "agent.draft",
                MoldyStep.step_key == "draft",
                MoldyStep.source_ref == sid,
                MoldyProfile.main_generation == MoldyWork.main_generation,
                MoldyProfile.provision_state == "ready",
            )
        )
    ).one_or_none()
    if link is None:
        raise session_not_found()
    if link[0].state != "completed":
        from app.authz import registration
        from app.conversation_gate.policy import current_web_ingress_policy

        await registration.admit(db, ctx, "agent")
        policy = await current_web_ingress_policy(db, ctx.tenant_id)
        if link[1].policy_ref not in policy.accepted_versions():
            raise session_not_found()
    return link[0], link[1]
