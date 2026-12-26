"""Send to the provider itself with the company's key."""

from __future__ import annotations

from typing import Any

from app.agent_runtime.lease_model_factory import (
    LeaseModelSpec,
    LeaseOwnedModel,
    create_lease_chat_model,
)
from app.agent_runtime.lease_owned_model_client import public_model_route

from ..guard import GatewayGuard


@public_model_route()
def chat_model(guard: GatewayGuard, **params: Any) -> LeaseOwnedModel:
    route = guard.route
    spec = LeaseModelSpec(
        route.provider,
        route.model_name,
        api_key=route.api_key,
        base_url=route.base_url,
        params=params,
    )
    return create_lease_chat_model(spec, guard=guard)
