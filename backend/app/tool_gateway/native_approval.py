"""Consume a card for a native LangChain call after LangChain has applied any approved edit."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from langchain_core.messages import ToolMessage
from langgraph.config import get_config

from app.approvals.unattended import blocked_result
from app.chat_recovery.receipts import (
    ApprovedCall,
    approved_call,
    current_dispatch,
    is_approved_call,
)
from app.models import ConversationRunToolReceipt
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from app.tool_gateway.approvals import authorize, grant_for_call, reask
from app.tool_gateway.contracts import PreparedCall, ToolCallContext, ToolDescriptor
from app.tool_gateway.dispatch import _run, run_session
from app.tool_gateway.results import failure_message, refused
from app.tool_gateway.run_approval import nobody_answers
from app.tools.keys import part_named, parts_of, ref_of
from app.tools.risk import get_tool_risk


async def review_native(
    request: Any, *, preapproved: bool = False
) -> ToolMessage | ApprovedCall | None:
    """``preapproved``: the run started with an administrator's permission to make this call
    without asking, so the permission is read again although there is no card to consume."""
    tool = request.tool
    call = request.tool_call
    if tool is None or getattr(tool, "descriptor", None) is not None or not call.get("id"):
        return None
    if is_approved_call(call["id"]):
        return None
    try:
        config = get_config()
    except RuntimeError:
        return None
    context = config.get("configurable", {})
    tenant = context.get(CHECKPOINT_TENANT_KEY)
    run_id = context.get("moldy_run_id")
    if not run_id or not tenant:
        return None
    ctx = ToolCallContext(tenant_id=str(tenant), run_id=str(run_id), config=config)
    async with run_session(UUID(str(tenant))) as db:
        run = await _run(db, ctx)
        if not run:
            return failure_message(refused("availability_unknown"), call["name"], call["id"])
        grant = await grant_for_call(db, run, call["id"])
        if grant is None and not preapproved:
            return None
        args = call.get("args") or {}
        part = part_named(call["name"], args)
        ref = (parts_of(tool).get(part) if part else None) or ref_of(tool)
        descriptor = ToolDescriptor(
            ref.key,
            "builtin",
            call["name"],
            (),
            ref.name,
            "",
            {},
            "",
            "",
            get_tool_risk(tool),
            "none",
        )
        prepared = PreparedCall(descriptor, call["id"], args)
        decision = await authorize(db, ctx, run, prepared)
        if decision.refusal:
            return failure_message(refused(decision.refusal), call["name"], call["id"])
        if decision.grant_id and (current := current_dispatch(call["id"])):
            current.resource_key = ref.key
            current.grant_id = decision.grant_id
            receipt = await db.get(ConversationRunToolReceipt, (run.id, current.call.storage_id))
            if receipt:
                receipt.resource_key = ref.key
                receipt.approval_grant_id = decision.grant_id
        await db.commit()
    if decision.reask:
        if nobody_answers():
            return blocked_result(call)
        reask(prepared, decision)
        return failure_message(refused(decision.reask), call["name"], call["id"])
    if decision.grant_id:
        return ApprovedCall(UUID(str(run_id)), call["id"], call["name"], ref.key, decision.grant_id)
    return None


async def reviewed(
    request: Any, handler: Callable[[Any], Awaitable[Any]], *, preapproved: bool = False
) -> Any:
    decision = await review_native(request, preapproved=preapproved)
    if isinstance(decision, ApprovedCall):
        with approved_call(decision):
            return await handler(request)
    return decision if decision is not None else await handler(request)
