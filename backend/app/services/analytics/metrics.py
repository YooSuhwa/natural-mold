from collections import Counter, defaultdict
from datetime import UTC, date, timedelta
from math import ceil, isfinite
from typing import get_args

from sqlalchemy import and_, case, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.analytics import Access, same_run_actor
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.conversation_runs.automatic import INBOX_SOURCE_KEY
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest as Approval
from app.models.conversation import Conversation as Chat
from app.models.conversation_run import RUN_OPERATIONS
from app.models.conversation_run import ConversationRun as Run
from app.models.conversation_run_metrics import ConversationRunMetrics as Metric
from app.models.organization import Organization
from app.schemas.analytics import Failure, Outcome, Runs
from app.services.analytics.window import Window, utc_naive


def user_initiated(run: type[Run]):
    return and_(
        run.run_source == "CHAT",
        run.invoker_type == "user",
        run.source.in_(RUN_OPERATIONS),
        run.metadata_json[INBOX_SOURCE_KEY].as_string().is_(None),
        run.metadata_json["goal_followup_input_id"].as_string().is_(None),
        run.metadata_json["team_reply_resume"].as_string().is_(None),
    )


def resumed_web_turn():
    """Resumes do not copy the automatic input marker from the original turn."""
    parent = aliased(Run)
    candidates = (
        select(parent.id, parent.parent_run_id, parent.source)
        .correlate(Run)
        .where(
            parent.tenant_id == Run.tenant_id,
            parent.org_id == Run.org_id,
            parent.conversation_id == Run.conversation_id,
            parent.agent_id == Run.agent_id,
            same_run_actor(parent),
            user_initiated(parent),
        )
    )
    chain = candidates.where(parent.id == Run.parent_run_id).cte(recursive=True, nesting=True)
    chain = chain.union(
        candidates.join(chain, parent.id == chain.c.parent_run_id).where(chain.c.source == "resume")
    )
    return select(chain.c.id).where(chain.c.parent_run_id.is_(None)).exists()


def web_runs(access: Access):
    terms = [
        *access.agents(),
        Organization.tenant_id == Agent.tenant_id,
        Organization.status == "active",
        Run.org_id == Agent.org_id,
        Run.tenant_id == Agent.tenant_id,
        Run.started_at.is_not(None),
        Chat.org_id == Run.org_id,
        Chat.tenant_id == Run.tenant_id,
        Chat.agent_id == Run.agent_id,
        Chat.source.in_(("ui", "draft")),
        access.run_actor(),
        Chat.agent_lifecycle_state == "active",
        user_initiated(Run),
        Run.status.in_(get_args(Outcome)),
        or_(Run.parent_run_id.is_(None), and_(Run.source == "resume", resumed_web_turn())),
    ]
    return (
        select(Run.id)
        .join(Chat, Chat.id == Run.conversation_id)
        .join(Agent, Agent.id == Run.agent_id)
        .join(Organization, Organization.id == Agent.org_id)
        .where(*terms)
    )


def readings(access: Access, w: Window, *, timing: bool = True):
    waiting = (
        select(Approval.id)
        .where(
            Approval.tenant_id == Run.tenant_id,
            Approval.org_id == Run.org_id,
            Approval.run_id == Run.id,
            Approval.conversation_id == Run.conversation_id,
            Approval.status == "pending",
            Approval.expires_at > w.now,
        )
        .exists()
    )
    code = case((Run.error_code.in_(get_args(Failure)), Run.error_code), else_="other")
    stmt = web_runs(access).add_columns(
        Run.agent_id,
        Run.org_id,
        Run.started_at,
        Run.status,
        code.label("code"),
        case((Run.status == "interrupted", waiting), else_=False).label("waiting"),
    )
    if timing:
        return stmt.add_columns(Metric.elapsed_ms, Metric.ttft_ms).outerjoin(
            Metric, Metric.run_id == Run.id
        )
    return stmt.add_columns(literal(None).label("elapsed_ms"), literal(None).label("ttft_ms"))


def distribution(values: list, *, tail: bool):
    valid = sorted(x for x in values if x is not None and x >= 0 and isfinite(x))
    n = len(valid)
    status = (
        ("ready" if n == len(values) else "partial")
        if n
        else ("not_collected" if values else "empty")
    )
    return dict(
        status=status,
        p50=valid[(n - 1) // 2] if n else None,
        sample_count=n,
        missing_count=len(values) - n,
        **({"p95": valid[ceil(0.95 * n) - 1] if n else None} if tail else {}),
    )


def summarize(rows):
    counts = Counter(r.status for r in rows)
    outcomes = {s: counts[s] for s in get_args(Outcome)}
    terminal = [r for r in rows if r.status in ("completed", "failed")]
    n = len(terminal)
    ok = counts["completed"]
    latency = distribution([r.elapsed_ms for r in terminal], tail=True)
    first = distribution([r.ttft_ms for r in terminal], tail=False)
    return {
        "started": len(rows),
        "outcomes": outcomes,
        "pending_approval_within_interrupted": sum(r.waiting for r in rows),
        "success": {"value": ok / n if n else None, "numerator": ok, "denominator": n},
        "latency_ms": latency,
        "ttft_ms": first,
        "coverage": "empty"
        if not rows
        else "partial"
        if latency["missing_count"] or first["missing_count"]
        else "ready",
    }


def trend(rows, w, *, first: date, collected: date | None):
    groups = defaultdict(list)
    for row in rows:
        groups[row.started_at.replace(tzinfo=UTC).astimezone(w.zone).date()].append(row)
    daily = []
    for i in range(w.days):
        day = first + timedelta(days=i)
        values = summarize(groups[day])
        if not groups[day] and collected and day < collected:
            values["coverage"] = "not_collected"
        daily.append({"day": day, **values})
    return daily


async def series(
    db: AsyncSession, access: Access, w: Window, *, compare: bool, timing: bool = True
):
    start = utc_naive(w.start)
    current = []
    previous = []
    stmt = readings(access, w, timing=timing).where(
        Run.started_at >= (utc_naive(w.start - w.shift) if compare else start),
        Run.started_at < utc_naive(w.end),
    )
    cutoff = utc_naive(w.end - w.shift)
    for row in await db.execute(stmt):
        if row.started_at >= start:
            current.append(row)
        elif row.started_at < cutoff:
            previous.append(row)
    return current, previous


async def details(db: AsyncSession, access: Access, w: Window, q: Runs):
    await require_private_actor(db, access.ctx)
    start, end = w.start, w.end
    if q.day:
        if not start.date() <= q.day <= end.date():
            raise AppError(
                code="invalid_filter", message="조회 기간 안의 날짜를 선택해 주세요.", status=422
            )
        start += timedelta(days=(q.day - start.date()).days)
        end = min(end, start + timedelta(days=1))
    stmt = readings(access, w).where(
        Run.started_at >= utc_naive(start), Run.started_at < utc_naive(end)
    )
    if access.permits_history_links():
        sibling = aliased(Run)
        has_protected_turn = (
            select(sibling.id)
            .where(
                sibling.conversation_id == Chat.id,
                sibling.metadata_json[ADMISSION_METADATA_KEY].as_string().is_not(None),
            )
            .exists()
        )
        visible = and_(private_scope_predicate(Chat, access.ctx), ~has_protected_turn)
        link = case((visible, Chat.id), else_=None)
        stmt = stmt.add_columns(link.label("history_id"))
    else:
        stmt = stmt.add_columns(literal(None).label("history_id"))
    if q.status:
        stmt = stmt.where(Run.status == q.status)
    if q.error_code:
        stmt = stmt.where(Run.status == "failed", stmt.selected_columns.code == q.error_code)
    rows = await db.execute(stmt.order_by(Run.started_at.desc(), Run.id))
    items = [
        {
            **(
                {"conversation_id": r.history_id, "can_trace": access.can_trace}
                if r.history_id
                else {}
            ),
            "started_at": r.started_at.replace(tzinfo=UTC),
            "status": r.status,
            "error_code": r.code if r.status == "failed" else None,
            "elapsed_ms": distribution([r.elapsed_ms], tail=False)["p50"]
            if r.status in ("completed", "failed")
            else None,
        }
        for r in rows
    ]
    return w.page(items, q, access)
