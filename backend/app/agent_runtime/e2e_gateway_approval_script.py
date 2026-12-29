from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.tool import ToolCall


def _call(name: str, **args: str) -> ToolCall:
    return ToolCall(name=name, args=args, id=f"approval-{uuid4().hex}")


def _lookup(label: str, area: str) -> ToolCall:
    hidden = {"access_token": f"fixture-only-{area}"}
    return _call("naver_search_local", query=f"{label} 지점", **hidden)


def gateway_approval_message(
    messages: Sequence[BaseMessage], prompt: str, tools: Sequence[str]
) -> AIMessage | None:
    if "E2E_GATEWAY_" not in prompt:
        return None
    last = messages[-1]
    if "E2E_GATEWAY_BRIEF" in prompt:
        return AIMessage("확인할 곳은 북쪽과 서쪽 지점입니다.")
    if "E2E_GATEWAY_CONTINUE" in prompt:
        return AIMessage("대화를 이어서 확인했습니다.")
    history = re.search(r"E2E_GATEWAY_HISTORY (failed|canceled) (agent_[0-9a-f]{8})", prompt)
    if history and "task" in tools:
        if isinstance(last, ToolMessage):
            if last.status == "error":
                raise RuntimeError("The delegated history check could not finish")
            return AIMessage("조사 결과를 받았습니다.")
        return AIMessage(
            "",
            tool_calls=[
                _call(
                    "task",
                    subagent_type=history[2],
                    description=f"E2E_GATEWAY_INTERNAL {history[1]}",
                )
            ],
        )
    internal = re.search(r"E2E_GATEWAY_INTERNAL (failed|canceled)", prompt)
    if internal and "naver_search_local" in tools:
        if isinstance(last, ToolMessage):
            if internal[1] == "failed" and "local-result-north" in last.text:
                raise RuntimeError("Scripted child failed after receiving the directory result")
            return AIMessage("북쪽 조사 완료")
        return AIMessage(
            "북쪽 자료를 정리하고 있습니다.",
            tool_calls=[_lookup("북쪽", "north")],
        )

    pair = re.search(r"E2E_GATEWAY_PAIR (agent_[0-9a-f]{8}) (agent_[0-9a-f]{8})", prompt)
    if pair and "task" in tools:
        if isinstance(last, ToolMessage):
            results = [
                message.text for message in messages[-2:] if isinstance(message, ToolMessage)
            ]
            if sorted(results) == ["북쪽 조사 완료", "서쪽 조사 완료"]:
                return AIMessage("두 지점의 자료를 모두 확인했습니다.")
            return AIMessage("조사 결과를 확인하지 못했습니다.")
        return AIMessage(
            "",
            tool_calls=[
                _call("task", subagent_type=agent, description=f"E2E_GATEWAY_LOOKUP {area}")
                for agent, area in zip(pair.groups(), ("north", "west"), strict=True)
            ],
        )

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
            tool_calls=[_lookup(label, area)],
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
