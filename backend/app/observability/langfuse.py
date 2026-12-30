from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import select

from app.config import settings
from app.observability.langfuse_context import LangfuseRunContext as LangfuseRunContext
from app.observability.langfuse_context import LangfuseTraceRecord as LangfuseTraceRecord
from app.observability.langfuse_metadata import _metadata_for_run, _tags_for_run, trace_attributes
from app.observability.langfuse_redaction import redact_payload as redact_payload

from .conversation_privacy import protect_chat_observability
from .otlp import (
    Trace,
    base_url,
    enabled,
    end,
    langfuse_enabled,
    set_values,
    start,
    trace_id_of,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.conversation_run import ConversationRun

logger = logging.getLogger(__name__)
OBSERVATIONS_PATH = "/api/public/v2/observations"
MAX_PAGES = 10
UNAVAILABLE = "Langfuse observations unavailable; showing local trace events fallback"
EMPTY = "Langfuse trace returned no observations; showing local trace events fallback"


def is_langfuse_enabled() -> bool:
    """Return whether a trace can be read back from Langfuse."""
    return langfuse_enabled()


def _trace_url(trace_id: str) -> str:
    project = settings.langfuse_project.strip().strip("/")
    return f"{base_url()}{f'/project/{project}' if project else ''}/traces/{trace_id}"


def build_langfuse_run_context(
    cfg: Any,
    *,
    run_id: str | None,
    source: str,
) -> LangfuseRunContext:
    """An API run is given by its public id, and traced under its row like every other run."""
    chat = source not in {"workflow", "trigger", "api"} or cfg.guardrail_rules is not None
    if not run_id or not enabled():
        return LangfuseRunContext(enabled=False, chat=chat)
    try:
        row_id = getattr(cfg, "conversation_run_id", None) or run_id
        trace_id = trace_id_of(row_id)
        metadata = _metadata_for_run(cfg, run_id=row_id, source=source)
        if row_id != run_id:
            metadata["moldy_api_run_id"] = run_id
        name = f"agent.{source}"
        return LangfuseRunContext(
            enabled=True,
            trace=LangfuseTraceRecord("langfuse", trace_id, _trace_url(trace_id))
            if langfuse_enabled()
            else None,
            spans=Trace(
                trace_id,
                trace_attributes(metadata, name),
                names=not protect_chat_observability(cfg, source=source),
            ),
            chat=chat,
            metadata=metadata,
            tags=_tags_for_run(cfg, source=source),
            root_name=name,
        )
    except Exception:
        logger.warning("Langfuse tracing disabled for this run", exc_info=True)
        return LangfuseRunContext(enabled=False, chat=chat)


async def waiting_since(db: AsyncSession, run: ConversationRun) -> datetime | None:
    """When the run that ``run`` resumes stopped for a person."""
    from app.models.conversation_run import ConversationRun

    if run.parent_run_id is None or not enabled():
        return None
    return await db.scalar(
        select(ConversationRun.completed_at).where(
            ConversationRun.id == run.parent_run_id, ConversationRun.status == "interrupted"
        )
    )


def record_wait(run: ConversationRun, since: datetime, until: datetime) -> None:
    """How long the run before this one waited for a person, on the trace of the run that went on.

    A span is sent once and whole, so nothing is written while the approval is still open.
    """
    metadata = {
        "langfuse_user_id": str(run.user_id),
        "langfuse_session_id": str(run.conversation_id),
        "moldy_tenant_id": str(run.tenant_id) if run.tenant_id else None,
        "moldy_org_id": str(run.org_id) if run.org_id else None,
        "moldy_agent_id": str(run.agent_id) if run.agent_id else None,
        "moldy_run_id": str(run.id),
    }
    trace = Trace(trace_id_of(str(run.id)), trace_attributes(metadata, "agent.resume"))
    span = start(trace, "span", "approval.wait", at=since)
    set_values(span, waited_run_id=run.parent_run_id)
    end(span, until)


async def fetch_langfuse_observations(
    trace_id: str,
) -> tuple[list[dict[str, Any]], str | None]:
    """Read a trace through the v2 API, which needs Langfuse v4 in its v4 write mode.

    Returns ``([], reason)`` on every failure. Callers then show the stored message events.
    """
    if not langfuse_enabled():
        return [], "Langfuse disabled"
    now = datetime.now(UTC)
    params = {
        "traceId": trace_id,
        "fields": "core,basic,time,io,metadata,model,usage,trace_context",
        "fromStartTime": (now - timedelta(days=30)).isoformat(),
        "toStartTime": (now + timedelta(minutes=5)).isoformat(),
        "limit": "100",
    }
    rows: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            for _ in range(MAX_PAGES):
                response = await client.get(
                    base_url() + OBSERVATIONS_PATH,
                    params=params,
                    auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
                )
                response.raise_for_status()
                page = response.json()
                rows += [{"traceId": trace_id, **row} for row in page["data"]]
                cursor = (page.get("meta") or {}).get("cursor")
                if not cursor:
                    break
                params["cursor"] = cursor
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        logger.warning("Langfuse observations were not read: %s %s", type(error).__name__, status)
        return [], UNAVAILABLE
    return (rows, None) if rows else ([], EMPTY)
