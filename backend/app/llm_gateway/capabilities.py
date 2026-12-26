from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from langchain_core.messages import BaseMessage

if TYPE_CHECKING:
    from app.models.model import Model


def catalog_details(model: Model) -> dict[str, Any]:
    details = {
        name: getattr(model, name, None)
        for name in (
            "context_window",
            "max_output_tokens",
            "supports_vision",
            "supports_function_calling",
        )
    }
    for kind in ("input", "output", "cache_read", "cache_write"):
        name = f"cost_per_{kind}_token"
        price = getattr(model, name, None)
        if price is not None:
            details[name] = str(price)
    return details


def requires_vision(messages: Sequence[BaseMessage]) -> bool:
    return any(
        isinstance(part, Mapping)
        and (
            part.get("type") in {"image", "image_url", "input_image"}
            or str(part.get("mime_type", "")).startswith("image/")
        )
        for message in messages
        if isinstance(message.content, list)
        for part in message.content
    )


def supports_request(
    *,
    supports_vision: bool | None,
    supports_function_calling: bool | None,
    context_window: int | None,
    needs_vision: bool,
    needs_tools: bool,
    input_tokens: int,
) -> bool:
    return not (
        (needs_vision and supports_vision is False)
        or (needs_tools and supports_function_calling is False)
        or (context_window is not None and input_tokens > context_window)
    )
