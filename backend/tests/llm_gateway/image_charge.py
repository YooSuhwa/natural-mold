"""Settle a synthetic image send through the same ledger used by its real transport."""

from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.llm_gateway.adapters import send_once
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, Route, Usage
from app.llm_gateway.credentials import guard_for_call
from app.llm_gateway.ledger import PostgresLedger
from app.models.conversation_run import ConversationRun
from app.services.chat.image_description_usage import ImageDescriptionBilling


async def book_image(
    maker: Callable[[], AsyncSession],
    context: OrgContext,
    run: ConversationRun,
    model_id: UUID,
    receipt_id: UUID,
    billing: ImageDescriptionBilling,
    *,
    incoming: int = 2,
    outgoing: int = 3,
) -> None:
    spec = CallSpec(
        "image_description",
        context.tenant_id,
        context.org_id,
        context.user_id,
        run.agent_id,
        run.id,
    )
    route = Route(
        "openai",
        billing.model_name,
        "fixture",
        model_id=model_id,
        input_price=billing.input_rate,
        output_price=billing.output_rate,
    )
    guard = guard_for_call(
        spec, route, limits=Limits(1, 1), ledger=PostgresLedger(maker, limits="observe")
    )

    async def answer() -> Usage:
        return Usage(incoming, outgoing)

    await send_once(
        guard, answer, measure=lambda used: used, input_tokens=incoming, event_id=receipt_id
    )
