from __future__ import annotations

import json
import re
from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.tool import ToolCall, tool_call

from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.model_factory import supports_temperature
from app.agent_runtime.runtime.model_response_content import hit_output_limit, limit_in_metadata
from app.execution_digest import canonical_bytes


def _require(value: object) -> None:
    if not value:
        raise ValueError("invalid_tool_call")


def _text(content: object) -> str:
    _require(isinstance(content, str | list))
    value = content_to_text(content)
    value.encode()
    return value


def _object(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _calls(items: list, *, anthropic: bool) -> list[ToolCall]:
    result = []
    for item in items:
        _require(isinstance(item, dict))
        if anthropic:
            arguments = item["input"]
            name = item["name"]
        else:
            _require(item["type"] == "function")
            function = item["function"]
            _require(isinstance(function["arguments"], str))
            arguments = json.loads(function["arguments"], object_pairs_hook=_object)
            name = function["name"]
        _require(isinstance(arguments, dict))
        canonical_bytes(arguments)
        result.append(tool_call(id=item["id"], name=name, args=arguments))
    _check_calls(result)
    return result


def _check_calls(calls: list[ToolCall]) -> None:
    ids = set()
    for call in calls:
        identifier, name = call["id"], call["name"]
        _require(isinstance(identifier, str) and re.fullmatch(r"[!-~]{1,512}", identifier))
        _require(identifier not in ids)
        _require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name))
        _require(isinstance(call["args"], dict))
        ids.add(identifier)


def _assistant(message: AIMessage, *, anthropic: bool) -> dict:
    _require(
        not hit_output_limit(message) and not message.invalid_tool_calls and message.tool_calls
    )
    calls = message.tool_calls
    _check_calls(calls)
    text = _text(message.content)
    if anthropic:
        blocks: list[dict] = [{"type": "text", "text": text}] if text else []
        blocks.extend(
            {"type": "tool_use", "id": call["id"], "name": call["name"], "input": call["args"]}
            for call in calls
        )
        return {"role": "assistant", "content": blocks}
    return {
        "role": "assistant",
        "content": text or None,
        "tool_calls": [
            {
                "type": "function",
                "id": call["id"],
                "function": {
                    "name": call["name"],
                    "arguments": canonical_bytes(call["args"]).decode(),
                },
            }
            for call in calls
        ],
    }


def _turns(messages: Sequence[BaseMessage], *, anthropic: bool) -> list[dict]:
    remaining = iter(messages)
    turns: list[dict] = []
    for message in remaining:
        if not isinstance(message, AIMessage):
            raise ValueError("invalid_tool_call")
        turns.append(_assistant(message, anthropic=anthropic))
        results = []
        for call in message.tool_calls:
            response = next(remaining, None)
            if not isinstance(response, ToolMessage):
                raise ValueError("invalid_tool_call")
            _require(response.tool_call_id == call["id"] and response.name in (None, call["name"]))
            content = _text(response.content)
            if anthropic:
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call["id"],
                        "content": content,
                        "is_error": response.status == "error",
                    }
                )
            else:
                turns.append({"role": "tool", "tool_call_id": call["id"], "content": content})
        if anthropic:
            turns.append({"role": "user", "content": results})
    return turns


def _definitions(tools: Sequence[dict], *, anthropic: bool) -> list[dict]:
    definitions = []
    names = set()
    for tool in tools:
        _require(tool["type"] == "function")
        function = tool["function"]
        name = function["name"]
        _require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name))
        _require(name not in names)
        names.add(name)
        parameters = function["parameters"]
        _require(parameters["type"] == "object")
        definition = {"name": name, "description": function.get("description", "")}
        _require(isinstance(definition["description"], str))
        if anthropic:
            definitions.append({**definition, "input_schema": parameters})
        else:
            if "strict" in function:
                _require(isinstance(function["strict"], bool))
                definition["strict"] = function["strict"]
            definitions.append(
                {"type": "function", "function": {**definition, "parameters": parameters}}
            )
    return definitions


def request_options(provider: str, model: str, output_limit: int) -> dict:
    options: dict = {"model": model, "stream": False}
    if provider == "openai_compatible":
        options.update(cache={"no-cache": True}, disable_fallbacks=True, num_retries=0)
    elif provider == "openai":
        options["service_tier"] = "default"
    elif provider == "anthropic":
        options["service_tier"] = "standard_only"
    else:
        raise ValueError("invalid_tool_call")
    if supports_temperature(provider, model):
        options["temperature"] = 0
    options["max_completion_tokens" if provider == "openai" else "max_tokens"] = output_limit
    return options


def request_body(
    provider: str,
    model: str,
    messages: Sequence[BaseMessage],
    tools: Sequence[dict],
    output_limit: int,
) -> bytes:
    _require(len(messages) >= 2)
    _require(isinstance(messages[0], SystemMessage) and isinstance(messages[1], HumanMessage))
    system, user = _text(messages[0].content), _text(messages[1].content)
    _require(system.strip() and user.strip())
    anthropic = provider == "anthropic"
    turns = [{"role": "user", "content": user}, *_turns(messages[2:], anthropic=anthropic)]
    body = request_options(provider, model, output_limit)
    body["messages"] = turns
    if anthropic:
        body["system"] = system
    else:
        turns.insert(0, {"role": "system", "content": system})
    if tools:
        body["tools"] = _definitions(tools, anthropic=anthropic)
    return canonical_bytes(body)


def finish_reason(body: dict, *, anthropic: bool) -> str | None:
    if anthropic:
        reason = body.get("stop_reason")
    else:
        choices = body.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            return None
        reason = choices[0].get("finish_reason")
    return reason if isinstance(reason, str) else None


def response_message(body: dict, *, anthropic: bool, reason: str | None, grade: bool) -> AIMessage:
    _require(not limit_in_metadata(body))
    if anthropic:
        _require(body["role"] == "assistant" and isinstance(body["content"], list))
        blocks = body["content"]
        _require(all(isinstance(block, dict) for block in blocks))
        calls = _calls([b for b in blocks if b["type"] == "tool_use"], anthropic=True)
        _require(reason == ("tool_use" if calls else "end_turn"))
        text = _text(blocks)
        metadata = {"stop_reason": reason}
    else:
        _require(isinstance(body["choices"], list) and len(body["choices"]) == 1)
        choice = body["choices"][0]
        message = choice["message"]
        _require(not limit_in_metadata(choice) and not limit_in_metadata(message))
        _require(message["role"] == "assistant" and not message.get("function_call"))
        _require(not message.get("refusal"))
        raw_calls = message.get("tool_calls")
        _require(raw_calls is None or isinstance(raw_calls, list))
        calls = _calls(raw_calls or [], anthropic=False)
        _require(reason == ("tool_calls" if calls else "stop"))
        text = "" if message.get("content") is None else _text(message["content"])
        metadata = {"finish_reason": reason}
    _require(not (grade and calls))
    _require(calls or text.strip())
    return AIMessage(content=text, tool_calls=calls, response_metadata=metadata)
