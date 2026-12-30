"""Resolve private platform reads for the current admitted execution."""

from datetime import UTC
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_platform import NAME, Boundary, ReadRequest
from app.agent_runtime.moldy_proposals import ProposalRequest
from app.agent_runtime.moldy_visuals import VisualRequest
from app.authz.conversation_agent_checks import current_authz, require_agent_run
from app.error_codes import conversation_not_found
from app.models.conversation_run import ConversationRun
from app.schemas.moldy import CandidateSearch, MainContext
from app.services.moldy_context import resolve_main_target
from app.services.moldy_directory_links import for_model


def authorized_source(run: ConversationRun) -> bool:
    if run.source in ("chat", "resume"):
        return True
    metadata = run.metadata_json or {}
    choice = metadata.get("moldy_fork_input")
    if choice is None and metadata.get("moldy_selection_input") is None:
        return run.source in ("edit", "regenerate") and isinstance(
            metadata.get("moldy_fork_main"), dict
        )
    return (
        run.source in ("edit", "regenerate")
        and isinstance(choice, str)
        and bool(choice)
        and choice == metadata.get("moldy_selection_input")
        and isinstance(metadata.get("moldy_fork_origin"), dict)
    )


async def read(
    db: AsyncSession,
    run: ConversationRun,
    request: ReadRequest | VisualRequest | ProposalRequest | Boundary,
) -> dict:
    from app.approvals import run_status, service
    from app.authz.org_context import OrgContext
    from app.config import settings
    from app.conversation_gate.ingress import inspect_text
    from app.conversation_gate.policy import current_web_ingress_policy, read_private_text_policy
    from app.models.conversation import Conversation
    from app.services.moldy_candidates import search
    from app.services.tenant_usage import my_usage_limit

    marker = (run.metadata_json or {}).get(NAME)
    if not (
        run.org_id
        and run.tenant_id
        and run.agent_id
        and run.run_source == "CHAT"
        and authorized_source(run)
        and run.status == "running"
        and marker
    ):
        raise conversation_not_found()
    ctx = OrgContext(run.org_id, run.tenant_id, run.user_id)
    main = MainContext.model_validate(marker)
    from app.services.moldy_models import check_model

    target = await resolve_main_target(db, ctx, run.conversation_id, main)
    if target is None:
        raise conversation_not_found()
    await check_model(db, ctx, target.profile_id)
    conversation = await db.get(Conversation, run.conversation_id)
    if not conversation or conversation.agent_id != run.agent_id:
        raise conversation_not_found()
    await require_agent_run(ctx, run.agent_id)
    if isinstance(request, ProposalRequest):
        from app.services.moldy_proposals import propose

        return await propose(db, ctx, run, main, request)
    if isinstance(request, Boundary) and request.overflow:
        from app.services.moldy_handover import mark_pressure

        await mark_pressure(db, ctx, run, main)
        return {"revision": main.context_revision}
    if isinstance(request, VisualRequest):
        if (run.metadata_json or {}).get("moldy_main_tools_v1") is not True:
            raise conversation_not_found()
        policy = await current_web_ingress_policy(db, ctx.tenant_id)
        if policy.mode != "off" and not settings.conversation_gate_web_enabled:
            raise conversation_not_found()
        encoded = request.model_dump_json()
        if (await inspect_text(policy, encoded, direction="egress")) != encoded:
            raise conversation_not_found()
        return request.model_dump(mode="json")
    if isinstance(request, Boundary) or request.kind in (
        "history",
        "history_range",
        "decisions",
        "summary",
    ):
        from app.agent_runtime.own_history import own_history
        from app.services.moldy_history import lookup

        with own_history():
            return await lookup(db, ctx, conversation, main, request)
    kind = request.kind
    if kind == "active_work":
        from uuid import UUID

        from app.services.moldy_tasks import work_page

        try:
            cursor = UUID(request.cursor) if request.cursor else None
        except ValueError as exc:
            raise conversation_not_found() from exc
        page = await work_page(db, ctx, cursor, main=main)
        await resolve_main_target(db, ctx, run.conversation_id, main)
        return {
            "items": [
                {
                    "work_id": str(item.work_id),
                    "state": item.state,
                    "waiting_for": item.waiting_for,
                    "revision": item.revision,
                    "instruction_revision": item.instruction_revision,
                }
                for item in page.items
            ],
            "cursor": str(page.next_cursor) if page.next_cursor else None,
        }
    if kind in ("selected", "recent_sessions", "agent", "room", "skill", "tool", "mcp_tool"):
        from uuid import UUID

        from app.services.moldy_forks import origin_of
        from app.services.moldy_selections import selected

        queue_id = (run.metadata_json or {}).get("moldy_selection_input")
        picks = (
            await selected(db, ctx, run.conversation_id, UUID(queue_id), receipt=origin_of(run))
            if queue_id
            else []
        )
        if picks:
            policy = await read_private_text_policy(db, ctx.tenant_id)
            for pick in picks:
                if (
                    "label" in pick
                    and await inspect_text(policy, pick["label"], direction="egress")
                    != pick["label"]
                ):
                    raise conversation_not_found()
        if kind == "recent_sessions":
            from app.services.moldy_recent import recent_sessions

            result = await recent_sessions(
                db, ctx, run, picks, keyword=request.query, since=request.since, as_of=request.as_of
            )
            await resolve_main_target(db, ctx, run.conversation_id, main)
            return result
        if kind == "selected":
            return for_model(run, kind, {"items": picks})
        chosen = [row for row in picks if row["kind"] == kind]
        if chosen:
            facts = [{} for _ in chosen]
            if kind == "agent":
                from app.services.moldy_introduction import introductions

                facts = await introductions(db, ctx, chosen)
                await resolve_main_target(db, ctx, run.conversation_id, main)
            return for_model(
                run,
                kind,
                {
                    "explicit": True,
                    "items": [
                        {
                            "name": row["label"],
                            "kind": kind,
                            "url": row["url"],
                            "position": row["position"],
                            **fact,
                        }
                        for row, fact in zip(chosen, facts, strict=True)
                    ],
                },
            )
    if kind == "usage":
        budget = await my_usage_limit(db, ctx)
        usage = budget.model_dump(
            mode="json",
            include={
                "available_amount",
                "available_reason",
                "periods",
                "is_blocked",
                "blocking_reasons",
                "recovery",
                "retry_at",
                "month_totals",
            },
        )
        usage["currency"] = "USD"
        for period, row in zip(budget.periods, usage["periods"], strict=True):
            if period.limit > 0:
                ratio = period.remaining * 100 / period.limit
                row["remaining_percent"] = str(
                    ratio.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
                )
        return {"url": "/settings/usage", "usage": usage}
    if kind == "approvals":
        return {"url": "/approvals", "pending": await service.pending_count(db, ctx)}
    if kind in ("running", "waiting", "failed"):
        runs = await run_status.list_runs(db, ctx, state=kind, limit=6, personal_only=True)
        return {
            "url": "/approvals",
            "items": [
                {
                    "status": item.status,
                    "created_at": item.created_at.replace(tzinfo=UTC).isoformat(),
                }
                for item in runs
                if item.mine and item.run_id != run.id
            ][:5],
        }
    result = await search(
        db,
        ctx,
        current_authz(),
        CandidateSearch(
            trigger="+",
            query=request.query,
            kinds=[kind],
            conversation_id=run.conversation_id,
            intent_hint="view",
        ),
    )
    names: dict[str, str] = {}
    if kind == "conversation" and result.items:
        from app.feature_settings import CHAT_PAST_CONVERSATIONS, effective_setting
        from app.services import agent_access_views

        urls = {row.url.removesuffix(f"/conversations/{row.id}") for row in result.items[:5]}
        visible = await agent_access_views.search_entries(
            db,
            current_authz(),
            ctx,
            lambda entry: (0, 0.0) if f"/agents/{entry.id}" in urls else None,
            len(urls),
        )
        names = {f"/agents/{entry.id}": entry.name for entry in visible if entry.name.strip()}
        await resolve_main_target(db, ctx, run.conversation_id, main)
        if (await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)).value is not True:
            return {"unavailable": True}
    policy = await read_private_text_policy(db, ctx.tenant_id)
    items = []
    for row in result.items[:5]:
        label = await inspect_text(policy, row.label[:200], direction="egress")
        item = {"name": label, "url": row.url, "kind": row.kind}
        if row.kind == "agent":
            if row.subtitle:
                item["description"] = await inspect_text(
                    policy, row.subtitle[:200], direction="egress"
                )
            if row.evidence_ref:
                item["matching_conversation"] = f"{row.url}/conversations/{row.evidence_ref}"
        elif row.kind == "conversation":
            agent_url = row.url.removesuffix(f"/conversations/{row.id}")
            if agent_url in names:
                item["agent_url"] = agent_url
                item["agent_name"] = await inspect_text(
                    policy, names[agent_url][:200], direction="egress"
                )
        items.append(item)
    return for_model(run, kind, {"items": items, "more": len(result.items) > 5})
