from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.tool import ToolCall


def _call(name: str, **args: str) -> ToolCall:
    return ToolCall(name=name, args=args, id=f"approval-{uuid4().hex}")


def gateway_approval_message(
    messages: Sequence[BaseMessage], prompt: str, tools: Sequence[str]
) -> AIMessage | None:
    if "E2E_GATEWAY_" not in prompt:
        return None
    last = messages[-1]
    lookup = re.search(r"E2E_GATEWAY_LOOKUP (north|west|south)", prompt)
    if lookup and "naver_search_local" in tools:
        area = lookup[1]
        label = {"north": "북쪽", "west": "서쪽", "south": "남쪽"}[area]
        if isinstance(last, ToolMessage):
            if f"local-result-{area}" in last.text:
                return AIMessage(f"{label} 조사 완료")
            return AIMessage("조회하지 않았습니다.")
        return AIMessage(
            "",
            tool_calls=[
                _call("naver_search_local", query=f"{label} 지점", api_key=f"fixture-only-{area}")
            ],
        )

    daily = re.search(r"E2E_GATEWAY_DAILY (http_[0-9a-f]{8}) (http_[0-9a-f]{8})", prompt)
    if daily and all(name in tools for name in daily.groups()):
        if not isinstance(last, ToolMessage):
            return AIMessage("", tool_calls=[_call(daily[1])])
        if last.name == daily[1] and "local-weather-ok" in last.text:
            return AIMessage("", tool_calls=[_call(daily[2])])
        if last.name == daily[2] and "local-rates-ok" in last.text:
            return AIMessage("날씨와 환율 조회를 마쳤습니다.")
        return AIMessage("요청한 조회를 마치지 못했습니다.")
    return None
