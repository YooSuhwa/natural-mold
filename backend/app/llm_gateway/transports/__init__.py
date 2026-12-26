"""Choose how a send leaves the worker."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.agent_runtime.lease_model_factory import LeaseOwnedModel
from app.config import settings
from app.llm_authz.contract import official

from ..contracts import Route
from ..guard import GatewayGuard
from . import agentgateway, direct


def through_agentgateway(route: Route) -> bool:
    """A registered address stays direct, whatever the setting says (``contract.official``)."""
    return settings.llm_gateway_transport == "agentgateway" and official(
        route.provider, route.base_url
    )


def chat_model(guard: GatewayGuard, **params: Any) -> LeaseOwnedModel:
    if not through_agentgateway(guard.route):
        return direct.chat_model(guard, **params)
    if guard.issue_token is None:
        from app.llm_authz.tokens import issue_token

        guard = replace(guard, issue_token=issue_token)
    return agentgateway.chat_model(guard, settings.llm_agentgateway_url, **params)
