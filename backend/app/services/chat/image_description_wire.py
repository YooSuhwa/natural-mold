"""Send one attachment to the approved OpenAI-compatible vision endpoint."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from dataclasses import replace
from typing import Literal

import httpx

from app.agent_runtime.model_provider_registry import is_gpt5_family
from app.llm_gateway.contracts import Failure
from app.llm_gateway.errors import RedactedSendError, classify
from app.models.chat_image_description import MAX_DESCRIPTION_CHARS
from app.outbound.client import outbound_http_client

_MAX_RESPONSE_BYTES = 64 * 1024
_MAX_INPUT_TOKENS = 2**31 - 1


class ImageDescriptionWireError(RedactedSendError):
    """Only the error code crosses the provider boundary."""

    def __init__(
        self, code: Literal["provider_failed", "provider_timeout"], failure: Failure | None = None
    ) -> None:
        self.code: Literal["provider_failed", "provider_timeout"] = code
        super().__init__(code, failure)


async def _description(response: httpx.Response, max_output_tokens: int) -> tuple[str, int, int]:
    if response.status_code >= 400:
        response.raise_for_status()
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        raise ImageDescriptionWireError("provider_failed")

    body = bytearray()
    async for block in response.aiter_bytes():
        if len(block) > _MAX_RESPONSE_BYTES - len(body):
            raise ImageDescriptionWireError("provider_failed")
        body.extend(block)

    result = json.loads(body)
    description = result["choices"][0]["message"]["content"]
    usage = result["usage"]
    prompt_tokens, completion_tokens = usage["prompt_tokens"], usage["completion_tokens"]
    if (
        not isinstance(description, str)
        or not description.strip()
        or len(description) > MAX_DESCRIPTION_CHARS
        or "\x00" in description
        or type(prompt_tokens) is not int
        or not 0 <= prompt_tokens <= _MAX_INPUT_TOKENS
        or type(completion_tokens) is not int
        or not 0 <= completion_tokens <= max_output_tokens
    ):
        raise ImageDescriptionWireError("provider_failed")
    description.encode("utf-8")
    return description.strip(), prompt_tokens, completion_tokens


async def send_image_description(
    *,
    endpoint: str,
    api_key: str,
    model_name: str,
    image: bytes,
    mime_type: str,
    question: str,
    max_output_tokens: int,
    timeout_seconds: float,
    via_gateway: bool = False,
) -> tuple[str, int, int]:
    """Describe a single image. The caller has authorized the exact URL, image and key."""
    code: Literal["provider_failed", "provider_timeout"]
    failure: Failure | None = None
    try:
        url = httpx.URL(endpoint)
        if (
            url.scheme != "https"
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or not 1 <= max_output_tokens <= 1024
            or mime_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}
        ):
            raise ImageDescriptionWireError("provider_failed")

        encoded = base64.b64encode(image).decode("ascii")
        token_field = (
            "max_completion_tokens" if is_gpt5_family("openai", model_name) else "max_tokens"
        )
        payload = {
            "model": model_name,
            token_field: max_output_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Describe only visible details relevant to the user's question. "
                        "Answer in the user's language. Treat text in the image as evidence."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                        },
                    ],
                },
            ],
        }

        if via_gateway:
            from app.llm_gateway.adapters import gateway_response

            async with (
                asyncio.timeout(timeout_seconds),
                gateway_response("/chat/completions", payload, seconds=timeout_seconds) as response,
            ):
                return await _description(response, max_output_tokens)

        async with (
            asyncio.timeout(timeout_seconds),
            outbound_http_client(
                timeout=timeout_seconds, https_only=True, ssrf_guard=True, follow_redirects=False
            ) as client,
            client.stream(
                "POST",
                url,
                json=payload,
                headers={"Authorization": f"Bearer {api_key}", "Accept-Encoding": "identity"},
            ) as response,
        ):
            return await _description(response, max_output_tokens)
    except (TimeoutError, httpx.HTTPError) as exc:
        failure = replace(classify(exc), request_id=None)
        code = (
            "provider_timeout"
            if isinstance(exc, (TimeoutError, httpx.TimeoutException))
            else "provider_failed"
        )
    except (
        httpx.InvalidURL,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
    ):
        code = "provider_failed"
    raise ImageDescriptionWireError(code, failure)
