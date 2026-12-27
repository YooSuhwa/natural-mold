"""Shared helpers for the Agent / MCP marketplace publish services.

``agent_spec`` and ``mcp_server`` publish JSON snapshot payloads and
share the same item/version/ACL/publication-link bookkeeping. This
module holds the common pieces so the two services stay in sync.

Note: ``install_service`` keeps its own private ``_slugify`` / ``_now``
copies on purpose (documented module boundary) — do not fold those in.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.database import is_postgres
from app.error_codes import marketplace_manage_forbidden, marketplace_secret_detected
from app.marketplace.access import can_manage_item
from app.marketplace.payloads import scan_payload
from app.marketplace.secret_scan import is_suspicious_secret_value
from app.models.marketplace import (
    MarketplaceItem,
    MarketplaceItemACL,
    MarketplacePublicationLink,
    MarketplaceVersion,
)

if TYPE_CHECKING:
    from app.dependencies import CurrentUser
    from app.marketplace.schemas import PublishAgentIn, PublishMcpServerIn, PublishSkillIn


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def slugify(value: str, *, fallback: str) -> str:
    base = value.strip().lower().replace("_", "-").replace(" ", "-")
    cleaned = re.sub(r"[^a-z0-9-]+", "-", base).strip("-")
    return cleaned or fallback


def _available_slug(base: str, used: set[str]) -> str:
    candidate = base[:220]
    ordinal = 1
    while candidate in used:
        ordinal += 1
        suffix = f"-{ordinal}"
        candidate = base[: 220 - len(suffix)] + suffix
    return candidate


async def publication_item(
    db: AsyncSession,
    *,
    user: CurrentUser,
    context: OrgContext,
    resource_type: Literal["agent", "mcp", "skill"],
    source_id: uuid.UUID,
    body: PublishAgentIn | PublishMcpServerIn | PublishSkillIn,
) -> MarketplaceItem:
    if is_postgres(db):
        key = f"marketplace.publish:{context.org_id}:{context.user_id}:{resource_type}"
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )

    scope = (
        private_scope_predicate(MarketplaceItem, context),
        MarketplaceItem.resource_type == resource_type,
    )
    link = MarketplacePublicationLink
    source = {
        "agent": link.source_agent_id,
        "mcp": link.source_mcp_server_id,
        "skill": link.source_skill_id,
    }[resource_type]
    item = await db.scalar(
        select(MarketplaceItem)
        .join(link, link.item_id == MarketplaceItem.id)
        .where(
            *scope,
            MarketplaceItem.name == body.name,
            link.user_id == context.user_id,
            link.resource_type == resource_type,
            source == source_id,
        )
        .order_by(MarketplaceItem.updated_at.desc(), MarketplaceItem.id)
        .limit(1)
    )
    if item is not None:
        if not can_manage_item(item, user):
            raise marketplace_manage_forbidden()
        return item

    base = slugify(body.name, fallback="item" if resource_type == "skill" else resource_type)
    used = await db.scalars(select(MarketplaceItem.slug).where(*scope))
    item = MarketplaceItem(
        id=uuid.uuid4(),
        resource_type=resource_type,
        owner_user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        is_system=False,
        is_listed=False,
        name=body.name,
        slug=_available_slug(base, set(used)),
        description=body.description,
        icon_id=body.icon_id,
        visibility=body.visibility,
        status="draft",
        moderation_status="approved",
        source_kind="user",
        tags=list(body.tags) or None,
        categories=list(body.categories) or None,
    )
    db.add(item)
    await db.flush()
    return item


CREDENTIAL_PLACEHOLDER_RE = re.compile(r"=?\{\{\s*\$credentials\.[A-Za-z_][A-Za-z0-9_]*\s*\}\}")


def contains_credential_placeholder(value: Any) -> bool:
    if isinstance(value, str):
        return bool(CREDENTIAL_PLACEHOLDER_RE.search(value))
    if isinstance(value, dict):
        return any(contains_credential_placeholder(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(contains_credential_placeholder(item) for item in value)
    return False


def clean_mapping(value: dict | None) -> dict[str, Any]:
    if not value:
        return {}
    return {str(k): v for k, v in value.items() if v is not None}


def raise_if_payload_has_secrets(payload: dict[str, Any]) -> None:
    findings = scan_payload(payload)
    if not findings:
        return
    summary = ", ".join(f"{finding.path} ({finding.kind})" for finding in findings[:5])
    raise marketplace_secret_detected(f"payload contains potential secrets: {summary}")


def raise_if_mcp_config_has_literal_secrets(
    *,
    server_name: str,
    env_vars: dict | None,
    headers: dict | None,
    args: list | None = None,
) -> None:
    """Allowlist gate for MCP ``env_vars`` / ``headers`` / ``args`` on publish.

    The blocklist ``scan_payload`` misses opaque/custom secrets, so each
    literal value is run through ``is_suspicious_secret_value``. A flagged
    value blocks publication with an actionable hint to switch to
    ``{{$credentials.x}}`` interpolation. ``args`` list entries are checked
    too: a ``["--token", "<secret>"]`` style command line is just as leaky
    as an env var, and they have no header name so each string is judged on
    its value alone.
    """

    offenders: list[str] = []
    for key, value in (env_vars or {}).items():
        if is_suspicious_secret_value(value):
            offenders.append(f"env_vars.{key}")
    for key, value in (headers or {}).items():
        if is_suspicious_secret_value(value, header_name=str(key)):
            offenders.append(f"headers.{key}")
    for index, value in enumerate(args or []):
        if is_suspicious_secret_value(value):
            offenders.append(f"args[{index}]")
    if not offenders:
        return
    summary = ", ".join(offenders[:5])
    raise marketplace_secret_detected(
        f"MCP server '{server_name}' has literal secrets in {summary}; "
        "do not embed secrets — use {{$credentials.x}} interpolation instead "
        "and bind a credential before publishing"
    )


def raise_if_agent_base_url_has_literal_secret(
    *,
    label: str,
    base_url: object,
) -> None:
    """Allowlist gate for an agent model's ``base_url`` on publish.

    A ``base_url`` is normally a bare endpoint (``https://api.host/v1``),
    but an operator could paste a signed/credential-bearing URL. Reuse the
    same allowlist heuristic so the agent blueprint path can't smuggle a
    secret the standalone MCP path already rejects.
    """

    if not is_suspicious_secret_value(base_url):
        return
    raise marketplace_secret_detected(
        f"{label} base_url embeds a literal secret; "
        "do not embed secrets — use {{$credentials.x}} interpolation instead "
        "and bind a credential before publishing"
    )


async def next_version_number(db: AsyncSession, item_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.coalesce(func.max(MarketplaceVersion.version_number), 0)).where(
            MarketplaceVersion.item_id == item_id
        )
    )
    return int(result.scalar_one() or 0) + 1


async def create_acl(
    db: AsyncSession,
    *,
    item: MarketplaceItem,
    user_ids: list[uuid.UUID],
    permission: str = "install",
) -> None:
    existing = (
        (await db.execute(select(MarketplaceItemACL).where(MarketplaceItemACL.item_id == item.id)))
        .scalars()
        .all()
    )
    for row in existing:
        await db.delete(row)
    for user_id in user_ids:
        db.add(
            MarketplaceItemACL(
                item_id=item.id,
                user_id=user_id,
                permission=permission,
            )
        )


async def upsert_publication_link(
    db: AsyncSession,
    *,
    item: MarketplaceItem,
    user_id: uuid.UUID,
    resource_type: str,
    source_agent_id: uuid.UUID | None = None,
    source_mcp_server_id: uuid.UUID | None = None,
    source_skill_id: uuid.UUID | None = None,
) -> None:
    row = (
        await db.execute(
            select(MarketplacePublicationLink).where(MarketplacePublicationLink.item_id == item.id)
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            MarketplacePublicationLink(
                user_id=user_id,
                item_id=item.id,
                resource_type=resource_type,
                source_agent_id=source_agent_id,
                source_mcp_server_id=source_mcp_server_id,
                source_skill_id=source_skill_id,
            )
        )
        return
    row.user_id = user_id
    row.resource_type = resource_type
    row.source_agent_id = source_agent_id
    row.source_mcp_server_id = source_mcp_server_id
    row.source_skill_id = source_skill_id
    row.updated_at = now()


__all__ = [
    "CREDENTIAL_PLACEHOLDER_RE",
    "clean_mapping",
    "contains_credential_placeholder",
    "create_acl",
    "next_version_number",
    "now",
    "publication_item",
    "raise_if_agent_base_url_has_literal_secret",
    "raise_if_mcp_config_has_literal_secrets",
    "raise_if_payload_has_secrets",
    "slugify",
    "upsert_publication_link",
]
