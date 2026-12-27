"""Metered, single-send LiteLLM chat evaluations on a server-pinned origin."""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import httpx

from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.model_factory import supports_sampling
from app.chat_gateway_origin import gateway_origin
from app.config import settings
from app.exceptions import AppError
from app.outbound.client import outbound_http_client
from app.services.execution_contract.identity import digest

from .evidence import held


def endpoint(base_url: str | None) -> str:
    origin = settings.skill_evaluation_litellm_origin
    if (
        not origin
        or not origin.startswith("https://")
        or gateway_origin(origin, origin_only=True) != origin
        or base_url not in (f"{origin}/v1", f"{origin}/v1/")
    ):
        raise AppError(
            "pricing_unavailable",
            "평가용 LiteLLM HTTPS 주소와 모델 연결 주소를 확인해 주세요.",
            409,
        )
    return f"{origin}/v1"


@dataclass(frozen=True, slots=True)
class Receipt:
    content: str | None
    usage_metadata: dict[str, int]
    call_id: str
    charged: Decimal

    def reference(self, url: str) -> str:
        return digest([url, self.call_id])


def is_final_message(message: dict, *, direct_sdk: bool = False) -> bool:
    reason = message.get("finish_reason")
    end_turn = (
        direct_sdk
        and message.get("model_provider") == "anthropic"
        and message.get("stop_reason") == reason == "end_turn"
    )
    return (
        not any(
            message.get(k)
            for k in (
                "refusal",
                "tool_calls",
                "invalid_tool_calls",
                "function_call",
                "incomplete_details",
            )
        )
        and message.get("status") in (None, "completed")
        and (reason in (None, "stop") or end_turn)
        and message.get("normalized_finish_reason") in (None, "stop")
        and message.get("finish_state") in (None, "complete")
        and message.get("stop_reason") in (None, "end_turn")
    )


def answer_text(content: object) -> str | None:
    if not isinstance(content, str | list):
        return None
    if isinstance(content, list) and any(
        isinstance(block, dict)
        and (
            block.get("type") == "refusal"
            or (
                block.get("type") in ("tool_use", "tool_call", "function_call")
                and any(
                    key in block for key in ("name", "id", "input", "args", "arguments", "function")
                )
            )
        )
        for block in content
    ):
        return None
    text = content_to_text(content)
    return text if text.strip() else None


def read_receipt(response: httpx.Response) -> Receipt:
    call_id = response.headers.get("x-litellm-call-id", "")
    try:
        body = response.json()
        counts = body["usage"]
        incoming, outgoing = counts["prompt_tokens"], counts["completion_tokens"]
    except (ValueError, KeyError, TypeError) as exc:
        raise held() from exc
    fee = response.headers.get("x-litellm-response-cost", "")
    if (
        not re.fullmatch(r"[A-Za-z0-9_.:-]{1,512}", call_id)
        or len(fee) > 64
        or not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?", fee)
        or type(incoming) is not int
        or type(outgoing) is not int
        or min(incoming, outgoing) < 0
        or max(incoming, outgoing) > 2147483647
    ):
        raise held()
    try:
        raw = Decimal(fee)
        if not raw.is_finite() or raw < 0 or raw >= Decimal("1e12"):
            raise held()
        cost = raw.quantize(Decimal("0.00000001"))
        if raw and not cost:
            raise held()
    except InvalidOperation as exc:
        raise held() from exc
    choices = body.get("choices")
    text = None
    if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if (
            isinstance(message, dict)
            and is_final_message(body)
            and is_final_message(choices[0])
            and is_final_message(message)
            and choices[0].get("finish_reason") == "stop"
        ):
            text = answer_text(message.get("content"))
    return Receipt(
        text,
        {"input_tokens": incoming, "output_tokens": outgoing},
        call_id,
        cost,
    )


@dataclass(frozen=True, slots=True)
class Gateway:
    url: str
    key: str = field(repr=False)
    model: str
    limit: int

    async def ainvoke(self, messages: list[tuple[str, str]]) -> Receipt:
        system, user = messages
        async with outbound_http_client(
            https_only=True,
            ssrf_guard=True,
            environment_proxies=False,
            follow_redirects=False,
            timeout=settings.skill_evaluation_case_timeout_seconds,
        ) as client:
            response = await client.post(
                endpoint(self.url) + "/chat/completions",
                headers={"Authorization": "Bearer " + self.key},
                json={
                    "model": self.model,
                    **({"temperature": 0} if supports_sampling(self.model) else {}),
                    "max_tokens": self.limit,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": system[1]},
                        {"role": "user", "content": user[1]},
                    ],
                },
            )
            response.raise_for_status()
            return read_receipt(response)
