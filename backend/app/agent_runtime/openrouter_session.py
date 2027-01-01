"""Tell OpenRouter which requests belong to one chat.

It spreads a model over several providers, and each keeps a prompt cache of its own. Requests
with the same ``session_id`` go to the same one. No setting turns this off: it says nothing
about the chat, the user or the company, and it changes no answer.
"""

from __future__ import annotations

import hmac
from typing import Any

import httpx
from langchain_core.runnables.config import ensure_config

from app.security.key_provider import get_active_key


def _is_openrouter(client: Any) -> bool:
    url = httpx.URL(str(getattr(client, "base_url", "")))
    return url.scheme == "https" and url.host == "openrouter.ai"


class OpenRouterSession:
    """Mixed into the OpenAI-form clients that can be connected to OpenRouter."""

    root_client: Any
    root_async_client: Any

    def _get_request_payload(self, input_: Any, **kwargs: Any) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, **kwargs)  # type: ignore[misc]
        chat = ensure_config().get("configurable", {}).get("thread_id")
        if not chat or not all(map(_is_openrouter, (self.root_client, self.root_async_client))):
            return payload
        named = f"moldy:openrouter-session:v1\0{chat}".encode()
        session = hmac.digest(get_active_key().raw, named, "sha256").hex()
        payload["extra_body"] = {"session_id": session, **(payload.get("extra_body") or {})}
        return payload


__all__ = ["OpenRouterSession"]
