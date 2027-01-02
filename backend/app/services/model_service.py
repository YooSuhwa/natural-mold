"""Model catalog service — lookup helpers + operator CRUD (BE-S2).

The greenfield ``Model`` ORM no longer carries provider keys (those live in
``Credential``). Lookup helpers serve Builder / Assistant; the CRUD half backs
:mod:`app.routers.models`, which keeps HTTP concerns only (schema conversion,
``Depends`` guards, commits).

Transaction policy: the service ``flush``es, the calling router ``commit``s.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, NamedTuple

from fastapi import HTTPException, Request
from sqlalchemy import and_, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_resolution import key_fits_model, usable_chat_key
from app.agent_runtime.model_factory import supports_temperature, supports_top_p
from app.authz.agent_access import is_owner
from app.authz.agent_owner_settings import owner_keys, owner_only
from app.authz.company_catalog import model_scope
from app.authz.error_codes import authorization_error
from app.authz.model_access import require_company_model
from app.authz.org_context import OrgContext
from app.authz.resource_gate import LLM_MODEL, gate_list, gate_row
from app.authz.service import AuthzService
from app.credentials.boundary import has_expired
from app.dependencies import CurrentUser
from app.error_codes import model_not_found
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.model import Model
from app.schemas.model import ModelCreate, ModelUpdate
from app.services import audit_service
from app.services.model_connections import connection_model
from app.services.model_input_limits import known_input_limit
from app.services.model_metadata import enrich_model


async def resolve_model(db: AsyncSession, model_name: str, *, strict: bool = False) -> Model | None:
    """Look up a ``Model`` row by display name or ``provider:model_name``.

    ``strict=True`` skips the default-model fallback so the caller can detect
    "user asked for a specific model that doesn't exist" cases.

    Tolerant of duplicate ``Model`` rows (display_name / model_name lack a DB
    unique constraint, and ``is_default`` is a plain boolean). Each lookup
    selects a deterministic single row — ``is_default`` first, then oldest by
    ``created_at`` — instead of raising ``MultipleResultsFound``. The
    ``provider:model_name`` form matches provider too, so e.g.
    ``openai_compatible:claude-sonnet-4-6`` never collapses onto the
    ``anthropic`` row with the same ``model_name``.
    """

    order = (Model.is_default.desc(), Model.created_at.asc())
    platform = model_scope(None) & (Model.kind == "chat")

    result = await db.execute(
        select(Model).where(platform, Model.display_name == model_name).order_by(*order).limit(1)
    )
    model = result.scalars().first()
    if model:
        return model

    if ":" in model_name:
        provider_part, parsed = model_name.split(":", 1)
        result = await db.execute(
            select(Model)
            .where(platform, Model.provider == provider_part, Model.model_name == parsed)
            .order_by(*order)
            .limit(1)
        )
        model = result.scalars().first()
        if model:
            return model

    if strict:
        return None

    result = await db.execute(
        select(Model).where(platform, Model.is_default.is_(True)).order_by(*order).limit(1)
    )
    return result.scalars().first()


def check_kind(kind: str, dimensions: int | None, *, is_default: bool) -> None:
    """Memory plan Q14: an embedding model needs its vector width, a chat model has none,
    and only a chat model can be the default (agents bind the default)."""
    if kind == "embedding" and dimensions is None:
        raise HTTPException(status_code=422, detail="an embedding model needs its dimensions")
    if kind == "chat" and dimensions is not None:
        raise HTTPException(status_code=422, detail="only an embedding model has dimensions")
    if kind == "embedding" and is_default:
        raise HTTPException(status_code=422, detail="an embedding model cannot be the default")


async def list_models(
    db: AsyncSession,
    *,
    include_hidden: bool = False,
    context: OrgContext | None = None,
    kind: str | None = "chat",
    count_tenant_id: uuid.UUID | None = None,
) -> list[dict]:
    """Keep catalog visibility independent of the operator's company usage totals."""
    stmt = (
        select(Model)
        .where(model_scope(None if include_hidden or not context else context.tenant_id))
        .order_by(Model.is_default.desc(), Model.display_name)
    )
    if not include_hidden:
        stmt = stmt.where(Model.is_visible.is_(True))
    if kind is not None:
        stmt = stmt.where(Model.kind == kind)
    if count_tenant_id is None:
        return [serialize_model(model) for model in await db.scalars(stmt)]

    counted = (
        stmt.add_columns(func.count(Agent.id))
        .outerjoin(Agent, and_(Agent.model_id == Model.id, Agent.tenant_id == count_tenant_id))
        .group_by(Model.id)
    )
    return [serialize_model(model, agent_count=count) for model, count in await db.execute(counted)]


async def get_model(
    db: AsyncSession, model_id: uuid.UUID, *, for_update: bool = False
) -> Model | None:
    """Platform rows only: company models are managed under /api/tenants (E-07)."""
    query = select(Model).where(Model.id == model_id, model_scope(None))
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def load_model(
    db: AsyncSession, model_id: uuid.UUID, context: OrgContext | None, authz: AuthzService
) -> Model:
    """Catalog lookup is the legacy answer; ``llm_model#can_use`` decides when consulted.

    ``context`` is None only in legacy mode (``org_context_when_consulted``).
    """

    async def legacy() -> Model:
        model = await get_model(db, model_id)
        if not model:
            raise model_not_found()
        return model

    if context is None:
        return await legacy()
    model = await gate_row(authz, db, context, LLM_MODEL, model_id, "can_use", legacy)
    return require_company_model(model, context.tenant_id)


def model_version(model: Model, org_ids: Iterable[uuid.UUID] | None = None) -> str:
    values: dict[str, object] = {}
    for key in ModelUpdate.model_fields:
        value = getattr(model, key)
        values[key] = value.normalize() if isinstance(value, Decimal) else value
    values["org_ids"] = sorted(org_ids) if org_ids is not None else None
    contents = json.dumps({"id": model.id, **values}, sort_keys=True, default=str)
    return f'"{hashlib.sha256(contents.encode()).hexdigest()}"'


def serialize_model(model: Model, *, agent_count: int | None = None) -> dict:
    payload: dict = {
        "id": model.id,
        "version": model_version(model),
        "provider": model.provider,
        "model_name": model.model_name,
        "display_name": model.display_name,
        "kind": model.kind,
        "embedding_dimensions": model.embedding_dimensions,
        "base_url": model.base_url,
        "is_default": model.is_default,
        "is_visible": model.is_visible,
        "cost_per_input_token": model.cost_per_input_token,
        "cost_per_output_token": model.cost_per_output_token,
        "cost_per_cache_read_token": model.cost_per_cache_read_token,
        "cost_per_cache_write_token": model.cost_per_cache_write_token,
        "retires_on": model.retires_on,
        "successor_model_id": model.successor_model_id,
        "context_window": model.context_window,
        "max_output_tokens": model.max_output_tokens,
        "input_modalities": model.input_modalities,
        "output_modalities": model.output_modalities,
        "supports_vision": model.supports_vision,
        "supports_function_calling": model.supports_function_calling,
        "supports_reasoning": model.supports_reasoning,
        "supports_temperature": supports_temperature(model.provider, model.model_name),
        "supports_top_p": supports_top_p(model.provider, model.model_name),
        "source": model.source,
        "default_credential_id": model.default_credential_id,
        "agent_count": agent_count or 0,
        "agent_count_scope": "company" if agent_count is not None else None,
        "created_at": model.created_at,
    }
    try:
        enriched = enrich_model(f"{model.provider}/{model.model_name}")
        rankings = enriched.get("rankings")
        if rankings:
            payload["rankings"] = rankings
    except Exception:  # noqa: BLE001, S110 — enrichment is best-effort
        pass
    return payload


async def create_model(db: AsyncSession, *, data: ModelCreate) -> Model:
    """Register a new model row.

    409 on duplicate ``(provider, model_name)`` — an explicit SELECT before
    INSERT would race; we let the DB win and translate the IntegrityError.
    """

    if data.is_default and not data.is_visible:
        raise HTTPException(
            status_code=422,
            detail="cannot mark a hidden model as default",
        )
    check_kind(data.kind, data.embedding_dimensions, is_default=data.is_default)

    context_window = data.context_window
    if context_window is None and data.kind == "chat":
        context_window = known_input_limit(data.provider, data.model_name)
    model = Model(
        provider=data.provider,
        model_name=data.model_name,
        display_name=data.display_name,
        kind=data.kind,
        embedding_dimensions=data.embedding_dimensions,
        base_url=data.base_url,
        is_default=data.is_default,
        is_visible=data.is_visible,
        cost_per_input_token=data.cost_per_input_token,
        cost_per_output_token=data.cost_per_output_token,
        cost_per_cache_read_token=data.cost_per_cache_read_token,
        cost_per_cache_write_token=data.cost_per_cache_write_token,
        retires_on=data.retires_on,
        context_window=context_window,
        max_output_tokens=data.max_output_tokens,
        input_modalities=data.input_modalities,
        output_modalities=data.output_modalities,
        supports_vision=data.supports_vision,
        supports_function_calling=data.supports_function_calling,
        supports_reasoning=data.supports_reasoning,
        source=data.source,
        default_credential_id=data.default_credential_id,
    )
    db.add(model)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(f"model '{data.provider}:{data.model_name}' already exists"),
        ) from exc
    return model


def require_model_version(data: ModelUpdate, expected: str | None, current: str) -> None:
    versioned = {
        "cost_per_cache_read_token",
        "cost_per_cache_write_token",
        "retires_on",
        "successor_model_id",
    }
    if (expected is not None or versioned & data.model_fields_set) and expected != current:
        raise authorization_error("stale_version")


async def check_successor(db: AsyncSession, model: Model, data: ModelUpdate) -> uuid.UUID | None:
    updated = data.model_dump(exclude_unset=True)
    successor = updated.get("successor_model_id", model.successor_model_id)
    if successor and {"successor_model_id", "retires_on", "kind"} & updated.keys():
        today = datetime.now(UTC).date()
        start = max(today, updated.get("retires_on", model.retires_on) or today)
        found = await db.scalar(
            select(Model.id).where(
                Model.id == successor,
                model_scope(model.tenant_id),
                Model.kind == "chat",
                Model.is_visible.is_(True),
                Model.retires_on.is_(None) | (Model.retires_on > start),
            )
        )
        if found is None or successor == model.id or updated.get("kind", model.kind) != "chat":
            raise HTTPException(
                status_code=422, detail="종료일에 사용할 수 있는 다른 채팅 모델을 선택하세요."
            )
        return successor
    return None


async def update_model(db: AsyncSession, *, model: Model, data: ModelUpdate) -> list[str]:
    """Apply a partial update. Returns the changed field names (for audit)."""

    updated = data.model_dump(exclude_unset=True)
    final_default = updated.get("is_default", model.is_default)
    final_visible = updated.get("is_visible", model.is_visible)
    if final_default and not final_visible:
        raise HTTPException(
            status_code=422,
            detail="cannot mark a hidden model as default",
        )
    check_kind(
        updated.get("kind", model.kind),
        updated.get("embedding_dimensions", model.embedding_dimensions),
        is_default=final_default,
    )
    if updated.get("kind", model.kind) != model.kind:
        await ensure_model_unused(db, model.id)
    await check_successor(db, model, data)
    updated |= known_limit_after(model, updated)
    for key, value in updated.items():
        setattr(model, key, value)

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="model update would violate the (provider, model_name) uniqueness",
        ) from exc
    return sorted(updated.keys())


def known_limit_after(model: Model, changes: dict[str, Any]) -> dict[str, int | None]:
    """The input limit on record, when it is left blank or was only that of the old name."""
    old = (model.provider, model.model_name)
    new = (changes.get("provider", old[0]), changes.get("model_name", old[1]))
    if "context_window" in changes:
        typed = changes["context_window"] is not None
    elif model.kind != "chat":
        typed = model.context_window is not None
    else:
        typed = new == old or model.context_window != known_input_limit(*old)
    if typed or changes.get("kind", model.kind) != "chat":
        return {}
    return {"context_window": known_input_limit(*new)}


async def fill_catalog_facts(db: AsyncSession) -> int:
    """Give registered models the cache prices, last day and input limit they lack."""
    changed = 0
    for model in await db.scalars(select(Model).where(Model.kind == "chat").order_by(Model.id)):
        found = enrich_model(f"{model.provider}/{model.model_name}")
        facts: dict[str, object] = {
            name: Decimal(str(found[name]))
            for name in ("cost_per_cache_read_token", "cost_per_cache_write_token")
            if found.get(name) is not None
        }
        if day := found.get("retires_on"):
            facts["retires_on"] = date.fromisoformat(day)
        if limit := known_input_limit(model.provider, model.model_name):
            facts["context_window"] = limit
        filled = [
            await db.scalar(
                update(Model)
                .where(Model.id == model.id, getattr(Model, name).is_(None))
                .values({name: value})
                .returning(Model.id)
                .execution_options(synchronize_session="fetch")
            )
            for name, value in facts.items()
            if getattr(model, name) is None
        ]
        changed += any(filled)
    return changed


async def ensure_model_unused(db: AsyncSession, model_id: uuid.UUID) -> None:
    """Refuse deletion while any agent points at this model — the FK is
    non-null and the user almost never wants the cascade."""

    in_use = await db.execute(select(func.count(Agent.id)).where(Agent.model_id == model_id))
    count = in_use.scalar_one() or 0
    if count > 0:
        raise HTTPException(
            status_code=409,
            detail="사용 중인 모델이라 변경하거나 삭제할 수 없습니다.",
        )
    from app.services import memory_vectors

    if await memory_vectors.companies_using(db, model_id):
        raise HTTPException(
            status_code=409,
            detail="model is a company's memory vector model; turn it off there first",
        )


async def delete_model(db: AsyncSession, *, model: Model) -> None:
    await db.delete(model)
    await db.flush()


def model_metadata(model: Model) -> dict[str, object]:
    return {
        "provider": model.provider,
        "model_name": model.model_name,
        "display_name": model.display_name,
        "source": model.source,
        "is_default": model.is_default,
        "is_visible": model.is_visible,
        "has_base_url": bool(model.base_url),
        "default_credential_bound": model.default_credential_id is not None,
    }


async def record_model_audit(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    action: str,
    model: Model,
    metadata: dict[str, object] | None = None,
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action=action,
        target_type="model",
        target_id=model.id,
        target_name_snapshot=model.display_name or model.model_name,
        target_owner_user_id=None,
        outcome="success",
        request=request,
        metadata={**model_metadata(model), **(metadata or {})},
    )


KEY_MISMATCH = (
    "에이전트에 연결한 키를 이 모델에는 쓸 수 없어 저장하지 않았습니다. "
    "모델과 함께 쓸 키를 다시 골라 주세요."
)


def _route(model: Model) -> tuple[str, str]:
    return model.provider, (model.base_url or "").rstrip("/")


class _EditorChoice(NamedTuple):
    """What an editor's choice of model must keep to, as the agent runs now."""

    current: Model
    connected: uuid.UUID | None
    in_use: bool
    """The connected key is the one the agent runs on."""

    def keeps_key(self, chosen: Model) -> bool:
        same_key = self.in_use or chosen.default_credential_id == self.current.default_credential_id
        return _route(chosen) == _route(self.current) and same_key

    def other_key(self, spare: Model) -> uuid.UUID | None:
        """The key ``spare`` would add to those the agent runs on."""
        used = {self.connected, None if self.in_use else self.current.default_credential_id}
        return None if spare.default_credential_id in used else spare.default_credential_id


async def _editor_choice(db: AsyncSession, agent: Agent) -> _EditorChoice:
    current = await db.get_one(Model, agent.model_id)
    connected = agent.llm_credential_id
    key = await db.get(Credential, connected) if connected else None
    in_use = (
        key is not None
        and key.status == "active"
        and (has_expired(key) or await usable_chat_key(key, current) is not None)
    )
    return _EditorChoice(current, connected, in_use)


class OwnerOnlyModels(NamedTuple):
    model_ids: list[uuid.UUID]
    fallback_ids: list[uuid.UUID]


async def owner_only_models(
    db: AsyncSession, agent: Agent, context: OrgContext, authz: AuthzService
) -> OwnerOnlyModels:
    """The models on this person's list that ``require_model_choice`` leaves to the owner."""
    if is_owner(agent, context):
        return OwnerOnlyModels([], [])
    listed = await list_models(db, context=context)
    listed = await gate_list(authz, context, "llm_model", "can_use", listed, lambda row: row["id"])
    ids = [row["id"] for row in listed]
    models = list(await db.scalars(select(Model).where(Model.id.in_(ids))))
    choice = await _editor_choice(db, agent)
    kept = set(agent.model_fallback_list or ())
    spares = {m.id: choice.other_key(m) for m in models if str(m.id) not in kept}
    owned = set(await db.scalars(owner_keys(agent, spares.values())))
    return OwnerOnlyModels(
        [m.id for m in models if m.id != agent.model_id and not choice.keeps_key(m)],
        [spare for spare, key in spares.items() if key in owned],
    )


async def require_model_choice(
    db: AsyncSession,
    agent: Agent,
    context: OrgContext,
    *,
    model_id: uuid.UUID | None,
    fallback_ids: Iterable[uuid.UUID] | None = None,
    key_chosen: bool = False,
) -> None:
    """The keys an agent runs on do not follow a newly chosen model somewhere new.

    An editor's choice must be on their own model list and must not bring in a key of the
    owner's that the agent does not use: the model keeps the provider and address and, when
    no connected key is in use, the model's own default key. The owner may go anywhere but
    chooses the key again (``key_chosen``) when the connected one does not go there. Models
    the agent has are not asked about."""
    own = is_owner(agent, context)
    changed = model_id is not None and model_id != agent.model_id
    connected = agent.llm_credential_id
    if own and (not changed or key_chosen or connected is None):
        return
    if own:
        current = await db.get_one(Model, agent.model_id)
        chosen = await db.get(Model, model_id)
        key = await db.get(Credential, connected)
        kept_route = chosen is None or _route(chosen) == _route(current)
        if key is not None and not (kept_route and key_fits_model(key, chosen)):
            raise AppError("model_key_mismatch", KEY_MISMATCH, 422)
        return
    choice = await _editor_choice(db, agent)
    if changed:
        chosen = await connection_model(db, context, [model_id], "text")
        if not choice.keeps_key(chosen):
            raise owner_only(["model_connection"])
    kept = set(agent.model_fallback_list or ())
    for fallback_id in fallback_ids or ():
        if str(fallback_id) not in kept:
            spare = await connection_model(db, context, [fallback_id], "text")
            if await db.scalar(owner_keys(agent, [choice.other_key(spare)])):
                raise owner_only(["model_connection"])


__all__ = [
    "create_model",
    "delete_model",
    "ensure_model_unused",
    "get_model",
    "list_models",
    "model_metadata",
    "owner_only_models",
    "record_model_audit",
    "require_model_choice",
    "resolve_model",
    "serialize_model",
    "update_model",
]
