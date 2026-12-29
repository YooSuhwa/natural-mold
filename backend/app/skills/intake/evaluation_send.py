from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.llm_authz.tokens import issue_token
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, ReservedSend, Route
from app.llm_gateway.credentials import guard_for_call
from app.llm_gateway.errors import unsent_reason
from app.llm_gateway.guard import LOGICAL_CALL, GatewayGuard
from app.llm_gateway.key_reference import gateway_address
from app.llm_gateway.reserved import ReservedLedger, ReservedSendChanged
from app.services.execution_contract.effects import Claim
from app.services.execution_contract.settlement import Evidence
from app.services.skill_evaluation_worker_types import SkillEvaluationContext

from . import evaluation_gateway
from .evidence import held

SEND_PATH: Final = "llm_gateway"
CALLER = "skill_eval_paid"
DIRECT = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}
OPERATOR: Final = uuid5(NAMESPACE_URL, "urn:moldy:llm-gateway")

type GatewayCall = Callable[[GatewayGuard], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class SavedKey:
    """The key of a call, and the registered model that the send may name.

    ``api_key`` is empty when the authorization server opens the saved key for the send.
    """

    credential_id: UUID
    model_id: UUID | None = None
    api_key: str = field(default="", repr=False)


class NotSent(Exception):
    """No provider saw this call, so its reservation can be given back."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unsent(slot: str, reason: str) -> Evidence:
    return Evidence("unsent", slot, OPERATOR, reason)


class LlmGateway:
    """Send on the attempt that the evaluation claimed. It never reserves or books anything."""

    async def send(
        self,
        *,
        spec: CallSpec,
        route: Route,
        reserved: ReservedSend,
        limits: Limits,
        seconds: float,
        call: GatewayCall,
    ) -> Any:
        guard = guard_for_call(
            spec,
            route,
            limits=limits,
            ledger=ReservedLedger(reserved),
            seconds=seconds,
            issue_token=issue_token if route.transport == "agentgateway" else None,
        )
        outer = LOGICAL_CALL.set(None)
        try:
            return await call(guard)
        finally:
            LOGICAL_CALL.reset(outer)


gateway = LlmGateway()


def quoted_route(plan: dict, slot: str, actual: dict | None = None) -> tuple[str, str, str]:
    """The provider, model and address that the quote names for this slot."""
    if plan.get("kind") == "agent":
        purpose = slot.partition("/")[0]
        if (
            not actual
            or purpose not in ("agent", "grade")
            or actual.get("purpose") != purpose
            or actual != plan.get("slot_routes", {}).get(purpose)
            or slot not in plan.get("slots", [])
        ):
            raise held()
        provider, model, url = actual["provider"], actual["model_name"], actual["base_url"]
    elif plan.get("kind", "answer") == "answer" and actual is None:
        provider, model = plan["provider"], plan["model"]
        url = plan.get("gateway", DIRECT.get(provider))
    else:
        raise held()
    if provider == "openai_compatible":
        url = evaluation_gateway.endpoint(url)
    elif provider not in DIRECT or url != DIRECT[provider]:
        raise held()
    if not model:
        raise held()
    return provider, model, url


async def dispatch(
    db: AsyncSession,
    context: SkillEvaluationContext,
    slot: str,
    grant: Claim,
    *,
    seconds: float,
    call: GatewayCall,
    key: SavedKey,
    route: dict | None = None,
) -> Any:
    """Send the claimed call once. A quote without this path was issued by an older version."""
    ctx = context.organization
    plan = context.config["quote"]
    if (
        not grant.send
        or db.in_transaction()
        or not isinstance(ctx, OrgContext)
        or plan["tenant"] != str(ctx.tenant_id)
        or plan.get("send_path") != SEND_PATH
    ):
        raise held()
    provider, model, url = quoted_route(plan, slot, route)
    through = gateway_address(provider, url)
    try:
        return await gateway.send(
            spec=CallSpec(CALLER, ctx.tenant_id, ctx.org_id, ctx.user_id),
            route=Route(
                provider,
                model,
                "" if through else key.api_key,
                base_url=url,
                model_id=key.model_id,
                transport="agentgateway" if through else "direct",
                credential_id=key.credential_id,
            ),
            reserved=ReservedSend(context.run_id, slot, plan["quote_id"], grant.attempt_id),
            limits=Limits(per_route=1, total=1),
            seconds=seconds,
            call=call,
        )
    except ReservedSendChanged as error:
        raise NotSent("reservation_changed") from error
    except Exception as error:
        if through and (reason := unsent_reason(error)):
            raise NotSent(reason) from error
        raise
