"""Credential destination checks for runtime MCP connections (plan 11.9, 11.4.1; F-11).

At call time a credentialed MCP config (``credential_destination`` from
``build_tools_config``) must target https (``CREDENTIAL_HTTP_ALLOWED_HOSTS`` excepted),
a host in the credential's ``allowed_hosts`` (empty: owner's own runs only) and, for
an OAuth token issued for an MCP resource, that resource's canonical origin
(``token_destination_allowed``, F-15). The gateway refuses blocked calls; the connection is never
opened. The transport is an ``outbound_http_client`` that stays https-only.
The SDK follows redirects only within the server's origin.
"""

from __future__ import annotations

from typing import Any

from app.credentials.mcp_oauth_spec import token_destination_allowed
from app.outbound.destination import CredentialDestination, OutboundBlockedError, check_destination


def mcp_destination_error(config: dict[str, Any]) -> str | None:
    destination = CredentialDestination.from_config(config.get("credential_destination"))
    if destination is None:
        return "credential destination missing" if config.get("credentials") else None
    url = str(config.get("mcp_server_url") or "")
    try:
        check_destination(url, destination)
    except OutboundBlockedError as exc:
        return str(exc)
    values = config.get("credentials")
    resource = values.get("resource") if isinstance(values, dict) else None
    if resource and not token_destination_allowed(resource=str(resource), request_url=url):
        return "the OAuth token was issued for another MCP server"
    return None


def transport_credentialed(config: dict[str, Any]) -> bool:
    """A credentialed config connects https only (``app.mcp.sdk.http_client_factory``)."""

    return config.get("credential_destination") is not None


__all__ = ["mcp_destination_error", "transport_credentialed"]
