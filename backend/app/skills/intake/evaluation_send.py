import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol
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

PATHS = ("legacy", "llm_gateway")
NEW_PATH = "llm_gateway"
CALLER = "skill_eval_paid"
DIRECT = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}
OPERATOR: Final = uuid5(NAMESPACE_URL, "urn:moldy:llm-gateway")

type GatewayCall = Callable[[GatewayGuard], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class SavedKey:
    """The saved key of a call by its ID, and the registered model that the send may name."""

    credential_id: UUID
    model_id: UUID | None = None


class NotSent(Exception):
    """No provider saw this call, so its reservation can be given back."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unsent(slot: str, reason: str) -> Evidence:
    return Evidence("unsent", slot, OPERATOR, reason)


class ReservedGateway(Protocol):
    async def send(
        self,
        *,
        spec: CallSpec,
        route: Route,
        reserved: ReservedSend,
        limits: Limits,
        seconds: float,
        call: GatewayCall,
    ) -> Any: ...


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


gateway: ReservedGateway | None = LlmGateway()


def through_agentgateway(path: str | None, provider: str, url: str | None) -> bool:
    """The authorization server opens the key of this send, so the worker never does."""
    return path == "llm_gateway" and gateway_address(provider, url)


def _route(plan: dict, slot: str, actual: dict | None) -> dict[str, str]:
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
        provider = actual["provider"]
        model = actual["model_name"]
        url = actual["base_url"]
        transport = actual["transport"]
    elif plan.get("kind", "answer") == "answer" and actual is None:
        provider = plan["provider"]
        model = plan["model"]
        url = plan.get("gateway", DIRECT.get(provider))
        transport = "direct"
    else:
        raise held()
    if provider == "openai_compatible":
        url = evaluation_gateway.endpoint(url)
    elif provider not in DIRECT or url != DIRECT[provider]:
        raise held()
    if not model or transport not in ("direct", "agentgateway"):
        raise held()
    return {"provider": provider, "model_name": model, "base_url": url, "transport": transport}


async def dispatch(
    db: AsyncSession,
    context: SkillEvaluationContext,
    slot: str,
    grant: Claim,
    *,
    seconds: float,
    legacy: Callable[[], Awaitable[Any]] | None,
    call: GatewayCall,
    key: SavedKey | None = None,
    route: dict | None = None,
) -> Any:
    """Send the claimed call once, on the path its quote names."""
    ctx = context.organization
    plan = context.config["quote"]
    path = plan.get("send_path", "legacy")
    if (
        not grant.send
        or db.in_transaction()
        or not isinstance(ctx, OrgContext)
        or plan["tenant"] != str(ctx.tenant_id)
        or path not in PATHS
        or (plan.get("kind") == "agent" and "send_path" not in plan)
    ):
        raise held()
    pinned = _route(plan, slot, route)
    if path == "legacy":
        if pinned["transport"] != "direct" or legacy is None:
            raise held()
        async with asyncio.timeout(seconds):
            return await legacy()
    if gateway is None or key is None:
        raise held()
    through = through_agentgateway(path, pinned["provider"], pinned["base_url"])
    try:
        return await gateway.send(
            spec=CallSpec(CALLER, ctx.tenant_id, ctx.org_id, ctx.user_id),
            route=Route(
                pinned["provider"],
                pinned["model_name"],
                "",
                base_url=pinned["base_url"],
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
