from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError
from app.models.conversation_run import ConversationRun

_KEY = "execution_connection_profiles"
_PINS: ContextVar[Mapping[str, UUID] | None] = ContextVar("connection_profiles", default=None)


def profile_for(kind: str, resource_id: UUID | str) -> UUID | None:
    active = _PINS.get()
    return active.get(f"{kind}:{resource_id}") if active else None


def _changed() -> ConflictError:
    return ConflictError("connection_changed", "실행에 사용한 연결을 다시 확인해 주세요.")


def remember_profiles(run: ConversationRun, tools: Sequence[Mapping[str, Any]]) -> None:
    pinned: dict[str, str] = {}
    for tool in tools:
        profile = tool.get("profile_id")
        if not profile:
            continue
        if str(tool.get("resource_key")).startswith("provider:"):
            key = f"provider:{tool['resource_key']}"
        elif server := tool.get("mcp_server_id"):
            key = f"mcp_server:{server}"
        elif target := tool.get("tool_id"):
            key = f"tool:{target}"
        else:
            raise _changed()
        if pinned.setdefault(key, str(UUID(str(profile)))) != str(profile):
            raise _changed()
    if not pinned:
        return
    metadata = run.metadata_json or {}
    existing = metadata.get(_KEY, {})
    if not isinstance(existing, dict) or any(
        existing[key] != value for key, value in pinned.items() if key in existing
    ):
        raise _changed()
    run.metadata_json = {**metadata, _KEY: {**existing, **pinned}}


def resource_profiles() -> Iterator[tuple[str, UUID, UUID]]:
    for key, account in (_PINS.get() or {}).items():
        kind, _, resource = key.partition(":")
        if kind in ("tool", "mcp_server"):
            try:
                yield kind, UUID(resource), account
            except ValueError as exc:
                raise _changed() from exc


@contextmanager
def pinned_profiles(metadata: Mapping[str, Any] | None) -> Iterator[None]:
    raw = (metadata or {}).get(_KEY, {})
    if not isinstance(raw, dict):
        raise _changed()
    try:
        selected = {str(key): UUID(str(value)) for key, value in raw.items()}
    except ValueError as exc:
        raise _changed() from exc
    token = _PINS.set(selected)
    try:
        yield
    finally:
        _PINS.reset(token)


async def run_profiles(db: AsyncSession, run: ConversationRun) -> Mapping[str, Any] | None:
    if run.source != "resume" or _KEY in (run.metadata_json or {}):
        return run.metadata_json
    if not run.parent_run_id:
        raise _changed()
    parent = (
        await db.execute(
            select(ConversationRun.metadata_json).filter_by(
                id=run.parent_run_id,
                conversation_id=run.conversation_id,
                tenant_id=run.tenant_id,
                org_id=run.org_id,
                user_id=run.user_id,
            )
        )
    ).one_or_none()
    if parent is None:
        raise _changed()
    return parent[0]
