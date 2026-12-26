"""Single source of truth for "operator-managed API key" lookups.

Used by every system-billed flow:
- Fix Agent (``app.agent_runtime.assistant.assistant_agent``)
- Future builder / bootstrap flows

Tiered policy (mirror of the user-side
:func:`app.services.credential_resolver.resolve_credential_for_model`):

  1. ENV (``PROVIDER_API_KEY_MAP``) — bootstrap convenience so a clean
     install with only ``.env`` keeps working.
  2. ``Credential`` row with ``is_system=True`` matching the provider —
     operator manages keys via ``/settings/system-credentials``.
  3. ``None`` — caller surfaces the resulting LLM error.

User credentials are intentionally NOT consulted. System functions bill
the operator, not whichever user happens to be logged in.

Per-company service LLM (plan 8.9 시스템 LLM 설정, 10.x; E-07): with ``tenant_id`` the
company override row wins; a company without one inherits the platform default only
while its ``allow_system_models`` limit permits platform keys. A company row may name a
company shared credential of the same company, or a platform credential when allowed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import PROVIDER_API_KEY_MAP, PROVIDER_MAP
from app.authz.company_catalog import allows_system_models
from app.config import settings
from app.credentials import service as credential_service
from app.credentials.allowed_hosts import default_allowed_hosts
from app.credentials.boundary import open_values
from app.llm_gateway.key_reference import key_stays_with_authz
from app.models.credential import Credential
from app.models.organization import Tenant
from app.models.system_llm_setting import SystemLlmSetting
from app.outbound.destination import CredentialDestination, OutboundBlockedError, check_destination
from app.outbound.hosts import host_allowed

logger = logging.getLogger(__name__)


class SystemModelNotConfiguredError(Exception):
    """Raised when a system LLM role has no credential/model selected.

    Per ADR-019 §결정2 there is no silent ``.env`` fallback — a missing
    operator selection surfaces explicitly so configuration gaps never hide.
    """

    def __init__(self, role: str) -> None:
        self.role = role
        super().__init__(
            f"System LLM role '{role}' is not configured. "
            "An operator must complete the System LLM settings."
        )


@dataclass(frozen=True)
class ResolvedSystemModel:
    """Everything needed to build a chat/image model for a system role."""

    provider: str
    model_name: str
    api_key: str | None = field(repr=False)
    base_url: str | None
    tenant_credential: bool = False
    credential_id: UUID | None = None


async def resolve_system_api_key(db: AsyncSession, provider: str) -> str | None:
    """ENV → ``is_system=True`` Credential lookup → ``None``."""

    env_key = PROVIDER_API_KEY_MAP.get(provider)
    if env_key and (settings.llm_gateway_transport != "agentgateway" or provider == "openrouter"):
        return env_key

    definition = credential_service.PROVIDER_TO_DEFINITION_KEY.get(provider, provider)
    cred = await credential_service.find_system_by_definition(db, definition)
    if cred is None or cred.status != "active":
        return None
    try:
        payload = await open_values(cred, "system")
    except Exception:
        logger.exception("System credential %s decryption failed", cred.id)
        return None
    api_key = payload.get("api_key") or payload.get("token")
    return str(api_key) if api_key else None


async def get_setting(
    db: AsyncSession, role: str, *, tenant_id: UUID | None = None
) -> SystemLlmSetting | None:
    """The platform row for ``role`` (or ``tenant_id``'s override row), or ``None``."""
    scope = (
        SystemLlmSetting.tenant_id.is_(None)
        if tenant_id is None
        else SystemLlmSetting.tenant_id == tenant_id
    )
    return await db.scalar(
        select(SystemLlmSetting)
        .where(SystemLlmSetting.role == role, scope)
        .execution_options(populate_existing=True)
    )


async def _active_company(db: AsyncSession, tenant_id: UUID) -> Tenant | None:
    tenant = await db.get(Tenant, tenant_id, populate_existing=True)
    return tenant if tenant is not None and tenant.status == "active" else None


async def setting_credential(
    db: AsyncSession, credential_id: UUID, *, tenant: Tenant | None
) -> Credential | None:
    """A platform credential, or (with ``tenant``) one of its shared credentials; a platform
    credential for a company only while the company may use platform keys."""
    platform = Credential.is_system.is_(True) & Credential.tenant_id.is_(None)
    scope = platform
    if tenant is not None:
        company = (
            (Credential.scope == "tenant")
            & (Credential.tenant_id == tenant.id)
            & Credential.org_id.is_(None)
        )
        scope = (company | platform) if allows_system_models(tenant) else company
    return await db.scalar(
        select(Credential)
        .where(Credential.id == credential_id, scope)
        .execution_options(populate_existing=True)
    )


def allows_model_destination(
    credential: Credential, endpoint: str | None, key_url: str | None, *, sends_key: bool
) -> bool:
    defaults = default_allowed_hosts(credential.definition_key)
    if not endpoint:
        return (
            not defaults
            or not credential.allowed_hosts
            or host_allowed(defaults[0], credential.allowed_hosts)
        )
    try:
        hosts = tuple(credential.allowed_hosts or defaults or ())
        if key_url:
            if httpx.URL(key_url.rstrip("/")) != httpx.URL(endpoint.rstrip("/")):
                return False
            if not hosts:
                hosts = (httpx.URL(key_url).host,)
        if not hosts:
            return False
        if sends_key:
            check_destination(endpoint, CredentialDestination(hosts, empty_ok=False))
        else:
            url = httpx.URL(endpoint)
            return url.scheme in {"http", "https"} and host_allowed(url.host, hosts)
    except (httpx.InvalidURL, OutboundBlockedError, ValueError):
        return False
    return True


def _provider(credential: Credential) -> str:
    definition = credential.definition_key
    return credential_service.LLM_DEFINITION_TO_ENV_KEY.get(definition, definition)


async def _model_values(
    credential: Credential, *, model_base_url: str | None = None, direct: bool = False
) -> tuple[str | None, str | None] | None:
    """``(key, address)``; ``("", None)`` when the authorization server keeps the key."""
    provider = _provider(credential)
    if credential.status != "active" or (provider not in PROVIDER_MAP and provider != "litellm"):
        return None
    if key_stays_with_authz(credential, provider, model_base_url, direct=direct):
        allowed = allows_model_destination(credential, model_base_url, None, sends_key=True)
        return ("", None) if allowed else None
    payload = await open_values(credential, "system")
    key = payload.get("api_key") or payload.get("token")
    key_url = payload.get("base_url") or None
    if key_url is not None and not isinstance(key_url, str):
        return None
    if not key and not (key_url and provider in {"openai_compatible", "litellm"}):
        return None
    if not allows_model_destination(
        credential, model_base_url or key_url, key_url, sends_key=bool(key)
    ):
        return None
    return str(key) if key else None, str(key_url) if key_url else None


async def resolve_system_model(
    db: AsyncSession, role: str, *, tenant_id: UUID | None, force_direct: bool = False
) -> ResolvedSystemModel:
    """Resolve the operator-selected model for a system ``role``.

    ``tenant_id`` is the company that the call is for. Its own setting wins, and a company that
    may not use platform models gets no other. ``None`` reads the platform's setting.
    ADR-019 §결정3. Reads the role's ``system_llm_settings`` row, loads the
    referenced ``is_system`` credential, and decrypts it to extract api_key /
    base_url. ``provider`` is the credential's ``definition_key`` (single
    source of truth). Raises :class:`SystemModelNotConfiguredError` if the
    role has no credential or model selected, or the credential is missing.
    """

    tenant = None
    if tenant_id is not None:
        tenant = await _active_company(db, tenant_id)
        if tenant is None:
            raise SystemModelNotConfiguredError(role)
    setting = await get_setting(db, role, tenant_id=tenant_id)
    if tenant is not None and (setting is None or setting.credential_id is None):
        if not allows_system_models(tenant):
            raise SystemModelNotConfiguredError(role)
        tenant = None
        setting = await get_setting(db, role)
    if setting is None or setting.credential_id is None or not setting.model_name:
        raise SystemModelNotConfiguredError(role)

    cred = await setting_credential(db, setting.credential_id, tenant=tenant)
    if cred is None:
        raise SystemModelNotConfiguredError(role)
    values = await _model_values(cred, direct=force_direct or role == "image")
    if values is None:
        raise SystemModelNotConfiguredError(role)
    api_key, base_url = values
    return ResolvedSystemModel(
        provider=_provider(cred),
        model_name=setting.model_name,
        api_key=api_key,
        base_url=base_url,
        tenant_credential=cred.scope == "tenant",
        credential_id=cred.id,
    )


async def open_model_key(
    db: AsyncSession,
    *,
    credential_id: UUID | None,
    provider: str,
    tenant: Tenant,
    model_base_url: str | None = None,
    direct: bool = False,
) -> tuple[str | None, str | None]:
    """``(api_key, base_url)`` for a company's service model (memory embeddings, Q14): the
    model's own credential (``setting_credential`` limits), else the platform credential of
    its provider while the company may use platform keys; ``(None, None)`` when neither."""
    key, base_url, _ = await open_model_credential(
        db,
        credential_id=credential_id,
        provider=provider,
        tenant=tenant,
        model_base_url=model_base_url,
        direct=direct,
    )
    return key, base_url


async def open_model_credential(
    db: AsyncSession,
    *,
    credential_id: UUID | None,
    provider: str,
    tenant: Tenant,
    model_base_url: str | None = None,
    direct: bool = False,
) -> tuple[str | None, str | None, UUID | None]:
    """Also return the actual connection, including a provider-matched platform key."""
    company = await _active_company(db, tenant.id)
    if company is None:
        return None, None, None
    definition = credential_service.PROVIDER_TO_DEFINITION_KEY.get(provider, provider)
    if credential_id is not None:
        credential = await setting_credential(db, credential_id, tenant=company)
    elif allows_system_models(company):
        credential = await credential_service.find_system_by_definition(db, definition)
    else:
        credential = None
    if credential is None or credential.definition_key != definition:
        return None, None, None
    values = await _model_values(credential, model_base_url=model_base_url, direct=direct)
    if values is None:
        return None, None, None
    return *values, credential.id


__all__ = [
    "allows_model_destination",
    "open_model_key",
    "open_model_credential",
    "ResolvedSystemModel",
    "SystemModelNotConfiguredError",
    "get_setting",
    "resolve_system_api_key",
    "resolve_system_model",
]
