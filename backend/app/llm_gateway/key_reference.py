"""Key selection shared by the credential resolvers and both transports."""

from __future__ import annotations

from app.config import settings
from app.credentials.boundary import require_current
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.llm_authz.contract import official
from app.models.credential import Credential


def gateway_address(provider: str, base_url: str | None) -> bool:
    return settings.llm_gateway_transport == "agentgateway" and official(provider, base_url)


def key_stays_with_authz(
    credential: Credential,
    provider: str,
    base_url: str | None,
    *,
    direct: bool = False,
    redaction: bool = False,
) -> bool:
    """For an authorized saved connection, an empty key means 'bind its ID'.

    None still denotes a missing connection. An explicit address is evaluated before
    choosing the transport, including when the address comes from a model row. Only a masked
    read (``redaction``) goes on with an expired key.
    """
    if not redaction:
        require_current(credential)
    return (
        not direct
        and gateway_address(provider, base_url)
        and credential.id is not None
        and credential.status == "active"
        and credential.definition_key == PROVIDER_TO_DEFINITION_KEY.get(provider)
    )
