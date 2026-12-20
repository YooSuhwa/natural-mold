from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.moldy import MoldyContext


def predecessors(ctx: OrgContext, cid: UUID):
    address = aliased(MoldyContext)
    return (
        select(MoldyContext)
        .join(
            address,
            (address.profile_id == MoldyContext.profile_id)
            & (address.main_conversation_id == MoldyContext.main_conversation_id)
            & (address.main_generation == MoldyContext.main_generation),
        )
        .where(
            private_scope_predicate(address, ctx),
            private_scope_predicate(MoldyContext, ctx),
            address.execution_conversation_id == cid,
            address.purpose == "main",
            MoldyContext.active.is_(False),
            MoldyContext.purpose == "main",
            MoldyContext.context_revision < address.context_revision,
        )
        .order_by(MoldyContext.context_revision)
        .execution_options(populate_existing=True, autoflush=False)
    )
