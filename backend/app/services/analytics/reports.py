from collections import Counter, defaultdict
from datetime import UTC, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.analytics import Access
from app.authz.denials import not_found
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.organization import Organization
from app.schemas.analytics import Agents, Costs, Filters, Runs
from app.services.analytics.metrics import details, series, summarize, trend, web_runs
from app.services.analytics.spend import accounts, charges
from app.services.analytics.window import Window, utc_naive


def sort_agents(items, q: Agents):
    key = q.sort or ("bad" if q.attention else "n")

    def value(row):
        return {
            "name": row["name"].casefold(),
            "n": row["started"],
            "bad": row["outcomes"]["failed"],
            "sr": row["success"]["value"],
            "p95": row["latency_ms"]["p95"],
            "cost": Decimal(row["cost"]) if row["cost"] is not None else None,
            "recent": row["recent"],
        }[key]

    ordered = sorted(items, key=lambda r: r["id"])
    present = [r for r in ordered if value(r) is not None]
    return sorted(present, key=value, reverse=q.order == "desc") + [
        r for r in ordered if value(r) is None
    ]


def attention(row):
    success = row["success"]
    return success["denominator"] >= 20 and success["value"] < 0.9


async def report(db: AsyncSession, access: Access, q: Filters, view: str):
    w = Window.read(q, access.zone)
    result = {
        "schema_version": "analytics.v1",
        "metric_version": "1A.1",
        "as_of": w.now,
        "window": w.describe(),
        "scope": access.scope,
        "can_tenant": access.can_tenant,
        "can_edit": access.can_edit,
        "next_cursor": None,
        "coverage": "ready",
    }
    if isinstance(q, Runs):
        if access.kind != "self":
            raise not_found()
        result.update(await details(db, access, w, q))
        return result
    stmt = select(Organization).where(
        Organization.tenant_id == access.tenant.id, Organization.status == "active"
    )
    if access.org_id and (not access.can_tenant or access.agent_id):
        stmt = stmt.where(Organization.id == access.org_id)
    choices = list(await db.scalars(stmt.order_by(Organization.name, Organization.id)))
    result["organizations"] = [{"id": o.id, "name": o.name} for o in choices]
    orgs = [o for o in choices if not access.org_id or o.id == access.org_id]
    names = {o.id: o.name for o in orgs}
    if view in ("overview", "costs", "organizations"):
        result["billing"], accounts_rows = await accounts(db, access, w, orgs)
        high = sorted(
            [r for r in accounts_rows if (r["budget"]["ratio"] or 0) > 0.8],
            key=lambda r: -r["budget"]["ratio"],
        )
        result["limit_attention"] = {"count": len(high), "first": high[0] if high else None}
        if isinstance(q, Costs):
            result["items"] = high if q.attention else accounts_rows
            return result
    targets = (
        await db.execute(
            select(Agent.id, Agent.name, Agent.org_id, Agent.created_at).where(
                *access.agents(), Agent.org_id.in_(names)
            )
        )
    ).all()
    if access.agent_id and not targets:
        raise not_found()
    compare = view in ("overview", "performance")
    unavailable = []
    if view == "performance":
        try:
            async with db.begin_nested():
                current, previous = await series(db, access, w, compare=True)
        except (OperationalError, DatabaseTimeout):
            current, previous = await series(db, access, w, compare=True, timing=False)
            unavailable.append("timing")
    else:
        current, previous = await series(db, access, w, compare=compare)
    if compare:
        created = min((target.created_at for target in targets), default=None)
        collected = created.replace(tzinfo=UTC).astimezone(w.zone).date() if created else None
        result.update(
            summarize(current),
            collected_from=collected,
            previous=summarize(previous),
            daily=trend(current, w, first=w.start.date(), collected=collected),
            previous_daily=trend(previous, w, first=w.start.date() - w.shift, collected=collected),
        )
    if view == "organizations":
        by_org = defaultdict(list)
        for row in current:
            by_org[row.org_id].append(row)
        result["items"] = [{**o, **summarize(by_org[o["id"]])} for o in accounts_rows]
        return result
    if view == "performance":
        agent = targets[0]
        try:
            async with db.begin_nested():
                settled = (await charges(db, access, w))[agent.id].result()
        except (OperationalError, DatabaseTimeout):
            settled = None
            unavailable.append("settled")
        reasons = Counter(r.code for r in current if r.status == "failed")
        history = (
            bool(current or previous)
            or await db.scalar(
                web_runs(access).where(ConversationRun.started_at < utc_naive(w.start)).limit(1)
            )
            is not None
        )
        result.update(
            agent={"id": agent.id, "name": agent.name, "organization": names[agent.org_id]},
            has_history=history,
            can_list=access.kind == "self",
            settled=settled,
            unavailable=unavailable,
            failures=[
                {"code": key, "count": count, "share": count / reasons.total()}
                for key, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0]))
            ],
        )
        return result
    by_agent = defaultdict(list)
    for row in current:
        by_agent[row.agent_id].append(row)
    costs = await charges(db, access, w)
    items = []
    for agent in targets:
        records = by_agent.get(agent.id, [])
        recent = max((r.started_at.replace(tzinfo=UTC) for r in records), default=None)
        charge = costs[agent.id]
        daily = Counter(r.started_at.replace(tzinfo=UTC).astimezone(w.zone).date() for r in records)
        created = agent.created_at.replace(tzinfo=UTC).astimezone(w.zone).date()
        days = (w.start.date() + timedelta(days=i) for i in range(w.days))
        items.append(
            dict(
                id=agent.id,
                name=agent.name,
                org_id=agent.org_id,
                organization=names[agent.org_id],
                recent=recent,
                cost=str(charge.amount) if charge.sample else None,
                trend=[
                    {"day": day, "started": daily[day] if day >= created or day in daily else None}
                    for day in days
                ],
                **summarize(records),
            )
        )
    failed = [r for r in items if attention(r)]
    if isinstance(q, Agents):
        result.update(w.page(sort_agents(failed if q.attention else items, q), q, access))
    else:
        first = min(failed, key=lambda r: (-r["outcomes"]["failed"], r["id"]), default=None)
        result.update(
            active=len(by_agent),
            eligible=len(items),
            fail_attention={"count": len(failed), "first": first},
        )
    return result
