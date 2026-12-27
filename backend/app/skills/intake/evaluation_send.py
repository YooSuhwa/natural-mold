from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.services.execution_contract.effects import Claim
from app.services.skill_evaluation_worker_types import SkillEvaluationContext

from . import evaluation_gateway
from .evidence import held

PATHS = ("legacy", "llm_gateway")
CALLER = "skill_eval_paid"
DIRECT = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}


class ReservedGateway(Protocol):
    def enabled(self, caller: str) -> bool: ...

    async def send(
        self,
        *,
        spec: dict[str, str | UUID | None],
        route: dict[str, str],
        reserved: dict[str, str | UUID],
        limits: tuple[int, int],
        payload: object,
    ) -> Any: ...


gateway: ReservedGateway | None = None


def new_path() -> str:
    return "llm_gateway" if gateway is not None and gateway.enabled(CALLER) else "legacy"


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
    legacy: Callable[[], Awaitable[Any]],
    payload: object,
    route: dict | None = None,
) -> Any:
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
        if pinned["transport"] != "direct":
            raise held()
        return await legacy()
    if gateway is None:
        raise held()
    return await gateway.send(
        spec={
            "caller": CALLER,
            "tenant_id": ctx.tenant_id,
            "org_id": ctx.org_id,
            "user_id": ctx.user_id,
            "run_id": None,
        },
        route=pinned,
        reserved={
            "job_id": context.run_id,
            "slot": slot,
            "quote_id": plan["quote_id"],
            "attempt_id": grant.attempt_id,
        },
        limits=(1, 1),
        payload=payload,
    )
