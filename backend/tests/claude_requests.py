"""Whether requests to Claude keep what was sent before, and whether their thinking still fits.

Claude reads its cache only while a request starts with the tools, the system text and the
messages of the request before it, and it refuses thinking whose earlier content changed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

_THINKING = ("thinking", "redacted_thinking")
type Request = dict[str, Any]


def signed(blocks: Sequence[dict[str, Any]], number: int) -> list[dict[str, Any]]:
    """The answer to request ``number``, whose thinking says so in what Claude signs."""
    keys = {"thinking": "signature", "redacted_thinking": "data"}
    return [
        {**block, keys[block["type"]]: f"thought-{number}"} if block["type"] in keys else block
        for block in blocks
    ]


def _unmarked(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _unmarked(item) for key, item in value.items() if key != "cache_control"}
    return [_unmarked(item) for item in value] if isinstance(value, list) else value


def _blocks(content: Any) -> list[dict[str, Any]]:
    return [{"type": "text", "text": content}] if isinstance(content, str) else content or []


def _parts(request: Request) -> list[tuple[str, str]]:
    """The content of a request in the order that Claude reads it."""
    parts = [("tool", tool) for tool in request.get("tools") or []]
    parts += [("system", block) for block in _blocks(request.get("system"))]
    for message in request["messages"]:
        parts += [(message["role"], block) for block in _blocks(message["content"])]
    return [(kind, json.dumps(_unmarked(part), ensure_ascii=False)) for kind, part in parts]


def rewritten(requests: Sequence[Request]) -> dict[int, str]:
    """The requests that do not start with all of the one before, with the first other part."""
    found = {}
    for number, (before, after) in enumerate(pairwise(map(_parts, requests)), 1):
        if after[: len(before)] != before:
            at = next(
                (at for at, (a, b) in enumerate(zip(before, after, strict=False)) if a != b),
                min(len(before), len(after)),
            )
            found[number] = f"{before[at : at + 1]} -> {after[at : at + 1]}"
    return found


def _shown(block: dict[str, Any]) -> str:
    content = block.get("content")
    return block.get("text") or "".join(map(_shown, _blocks(content))) or block["type"]


def cache_marks(request: Request) -> list[tuple[str, str]]:
    """Where a request is cached, in the order that Claude reads it."""
    marks = [("request", "")] if "cache_control" in request else []
    marks += [("tool", t["name"]) for t in request.get("tools") or [] if "cache_control" in t]
    blocks = [("system", block) for block in _blocks(request.get("system"))]
    for message in request["messages"]:
        blocks += [(message["role"], block) for block in _blocks(message["content"])]
    return marks + [(kind, _shown(block)) for kind, block in blocks if "cache_control" in block]


def uncached_ends(requests: Sequence[Request]) -> dict[int, tuple[str, str]]:
    """The requests that mark another place than where the one before them ended, though they go
    on from it. Claude would have to find that cache within twenty blocks."""
    found = {}
    for number, (before, after) in enumerate(pairwise(requests), 1):
        if not rewritten([before, after]) and cache_marks(after)[-2] != cache_marks(before)[-1]:
            found[number] = cache_marks(before)[-1]
    return found


def _thoughts(message: dict[str, Any]) -> list[str]:
    return [
        block.get("signature") or block["data"]
        for block in _blocks(message["content"])
        if message["role"] == "assistant" and block["type"] in _THINKING
    ]


def _before(request: Request, at: int) -> Any:
    said = [
        [
            message["role"],
            [block for block in _blocks(message["content"]) if block["type"] not in _THINKING],
        ]
        for message in request["messages"][:at]
    ]
    return _unmarked([request.get("tools"), request.get("system"), said])


def misfit_thinking(requests: Sequence[Request]) -> dict[int, list[str]]:
    """The requests that Claude refuses, with the thinking that was written after other content.

    ``signed`` made the answers, so each thought says which request it answered.
    """
    found: dict[int, list[str]] = {}
    for number, request in enumerate(requests):
        last = None
        for at, message in enumerate(request["messages"]):
            for thought in _thoughts(message):
                asked = requests[int(thought.removeprefix("thought-"))]
                sent = [item for one in asked["messages"] for item in _thoughts(one)]
                if _before(asked, len(asked["messages"])) != _before(request, at) or last != (
                    sent[-1] if sent else None
                ):
                    found.setdefault(number, []).append(thought)
                last = thought
    return found


def kept_thinking(request: Request) -> list[str]:
    return [thought for message in request["messages"] for thought in _thoughts(message)]


def spoken(request: Request) -> list[tuple[str, str]]:
    """Each text of the messages with its role, tool results left out."""
    return [
        (message["role"], block["text"])
        for message in request["messages"]
        for block in _blocks(message["content"])
        if block["type"] == "text"
    ]


def texts(request: Request) -> list[str]:
    """What the user messages of a request say, tool results left out."""
    return [text for role, text in spoken(request) if role == "user"]
