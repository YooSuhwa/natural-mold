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
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import PROVIDER_API_KEY_MAP
from app.authz.company_catalog import allows_system_models
from app.credentials import service as credential_service
from app.credentials.boundary import open_values
from app.models.credential import Credential
from app.models.organization import Tenant
from app.models.system_llm_setting import SystemLlmSetting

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
    api_key: str | None
    base_url: str | None
    tenant_credential: bool = False
    credential_id: UUID | None = None


async def resolve_system_api_key(db: AsyncSession, provider: str) -> str | None:
    """ENV → ``is_system=True`` Credential lookup → ``None``."""

    env_key = PROVIDER_API_KEY_MAP.get(provider)
    if env_key:
        return env_key

    cred = await credential_service.find_system_by_definition(db, provider)
    if cred is None:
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
    result = await db.execute(select(SystemLlmSetting).where(SystemLlmSetting.role == role, scope))
    return result.scalar_one_or_none()


async def setting_credential(
    db: AsyncSession, credential_id: UUID, *, tenant: Tenant | None
) -> Credential | None:
    """A platform credential, or (with ``tenant``) one of its shared credentials; a platform
    credential for a company only while the company may use platform keys."""
    if tenant is not None:
        company = await db.scalar(
            select(Credential).where(
                Credential.id == credential_id,
                Credential.scope == "tenant",
                Credential.tenant_id == tenant.id,
                Credential.org_id.is_(None),
            )
        )
        if company is not None or not allows_system_models(tenant):
            return company
    return await credential_service.get_system(db, credential_id)


async def resolve_system_model(
    db: AsyncSession, role: str, *, tenant_id: UUID | None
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

    tenant = None if tenant_id is None else await db.get(Tenant, tenant_id)
    setting = None
    if tenant is not None:
        setting = await get_setting(db, role, tenant_id=tenant.id)
        configured = setting is not None and setting.credential_id and setting.model_name
        if not configured:
            if not allows_system_models(tenant):
                raise SystemModelNotConfiguredError(role)
            setting, tenant = None, None
    if setting is None:
        setting = await get_setting(db, role)
    if setting is None or setting.credential_id is None or not setting.model_name:
        raise SystemModelNotConfiguredError(role)

    cred = await setting_credential(db, setting.credential_id, tenant=tenant)
    if cred is None:
        raise SystemModelNotConfiguredError(role)

    payload = await open_values(cred, "system")
    api_key = payload.get("api_key") or payload.get("token")
    base_url = payload.get("base_url")
    return ResolvedSystemModel(
        provider=credential_service.LLM_DEFINITION_TO_ENV_KEY.get(
            cred.definition_key, cred.definition_key
        ),
        model_name=setting.model_name,
        api_key=str(api_key) if api_key else None,
        base_url=str(base_url) if base_url else None,
        tenant_credential=cred.scope == "tenant",
        credential_id=cred.id,
    )


async def open_model_key(
    db: AsyncSession, *, credential_id: UUID | None, provider: str, tenant: Tenant
) -> tuple[str | None, str | None]:
    """``(api_key, base_url)`` for a company's service model (memory embeddings, Q14): the
    model's own credential (``setting_credential`` limits), else the platform credential of
    its provider while the company may use platform keys; ``(None, None)`` when neither."""
    key, base_url, _ = await open_model_credential(
        db, credential_id=credential_id, provider=provider, tenant=tenant
    )
    return key, base_url


async def open_model_credential(
    db: AsyncSession, *, credential_id: UUID | None, provider: str, tenant: Tenant
) -> tuple[str | None, str | None, UUID | None]:
    """Also return the actual connection, including a provider-matched platform key."""
    if credential_id is not None:
        credential = await setting_credential(db, credential_id, tenant=tenant)
    elif allows_system_models(tenant):
        definition = credential_service.PROVIDER_TO_DEFINITION_KEY.get(provider, provider)
        credential = await credential_service.find_system_by_definition(db, definition)
    else:
        credential = None
    if credential is None:
        return None, None, None
    payload = await open_values(credential, "system")
    api_key = payload.get("api_key") or payload.get("token")
    base_url = payload.get("base_url")
    return str(api_key) if api_key else None, str(base_url) if base_url else None, credential.id


__all__ = [
    "open_model_key",
    "open_model_credential",
    "ResolvedSystemModel",
    "SystemModelNotConfiguredError",
    "get_setting",
    "resolve_system_api_key",
    "resolve_system_model",
]
