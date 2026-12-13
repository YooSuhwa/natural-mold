"""The operator listing queue excludes platform rows and unpublished company scopes."""

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from app.authz.org_context import OrgContext
from app.models.marketplace import MarketplaceItem as Item


def listing_scope(context: OrgContext) -> ColumnElement[bool]:
    return and_(
        Item.tenant_id == context.tenant_id,
        Item.org_id.is_not(None),
        Item.is_system.is_(False),
        Item.visibility == "public",
        or_(Item.org_id == context.org_id, Item.tenant_publication == "approved"),
    )
