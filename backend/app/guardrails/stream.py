"""⑤ output: guard what streams to the user before it leaves (guardrail-minimum-plan.md §3.1).

``GuardrailStreamTransformer`` mutates LangGraph v3 protocol events in place, before the
built-in transformers snapshot them, so the SSE stream, the stored message events and the
``values`` snapshots carry the checked text. The chat path streams through v3
(``astream_events(version="v3")``); the older ``stream_mode="messages"`` path is not
production and only gets the stored-message check in the middleware.

Streamed text is held back: detection runs on a window once ``LOOKBACK + BURST`` characters
have arrived, everything but the last ``LOOKBACK`` is released, and the tail stays until more
text or the block's finish event. A value split across deltas is therefore seen whole; the
finish event carries the full checked text, which is what clients keep. Detection (the
model pack is a network call) runs about once per ``BURST`` characters, not per token.

A key or an address can be longer than that, so a word is only judged and released once it
ends. One that passes ``LONGEST`` is judged as far as it goes; if that hides it, the rest of it
is dropped.

An answer checked for keys and card numbers alone, as by default, does not wait for the window.
Both are whole once their words are, so finished words leave at once. Only a field such as
``password:`` is held as above, and judged together with what is already on the screen. So is
a word on the line of a masked value or the next one, which may hold another in a list of them.
"""

from __future__ import annotations

import string
from itertools import islice
from typing import Any, ClassVar

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.stream import StreamTransformer

from app.agent_runtime.write_failure import UnconfirmedEffectText, WriteFailureText
from app.guardrails.actions import Applied, block_notice
from app.guardrails.detectors import (
    end_of_stream,
    last_word_start,
    names_secret,
    open_end,
    outside_label,
    settled_end,
)
from app.guardrails.ordinary_values import MASKED_VALUES, goes_on_past
from app.guardrails.public_sources import OMITTED, has_signed_link, safe_tool_result
from app.guardrails.rules import RuleSet, Stage

LOOKBACK = 128
BURST = 128
LONGEST = 512
CONTEXT = 1_000
_VALUE = string.ascii_letters + string.digits + "０１２３４５６７８９_.~%+/=-!@#$^&*"


def _checks_words(rules: RuleSet, stage: Stage) -> bool:
    """Whether only keys and card numbers are looked for; names and addresses need a window."""
    return stage == "output" and all(
        rule.packs == ("common",)
        and rule.entities is not None
        and rule.entities <= {"SECRET", "CARD"}
        for rule in rules.rules
        if stage in rule.stages
    )


class StreamRedactor:
    """Held-back checking of streamed strings, one buffer per (key, field)."""

    def __init__(self, guard: Any) -> None:
        self.guard = guard
        self._held: dict[tuple[Any, ...], str] = {}
        self._shown: dict[tuple[Any, ...], str] = {}
        self._hidden: set[tuple[Any, ...]] = set()
        self._blocked: set[tuple[Any, ...]] = set()

    async def check(self, text: str, stage: Stage) -> str:
        """The whole text as it may be shown; a block becomes the notice."""
        if not text:
            return text
        if stage == "tool_result" and has_signed_link(text):
            return OMITTED
        [applied] = await self.guard.check([text], stage)
        if applied.blocked:
            return block_notice(applied.decisions, stage, self.guard.rules, for_display=True)
        return applied.text

    async def feed(self, key: tuple[Any, ...], text: str, stage: Stage) -> str:
        if key in self._blocked:
            return ""
        if key in self._hidden:
            text = text.lstrip(_VALUE)
            if not text:
                return ""
            self._hidden.discard(key)
        held = self._held.get(key, "") + text
        if stage == "tool_result" and has_signed_link(held):
            self._blocked.add(key)
            self._held.pop(key, None)
            return OMITTED
        before = self._shown.get(key, "")
        by_word = _checks_words(self.guard.rules, stage)
        *above, line = before.split("\n")
        listed = (row for row in reversed(above) if not goes_on_past(row))
        nearest = [line, *islice(listed, 1)]
        in_list = any(mask in line for line in nearest for mask in MASKED_VALUES)
        may_follow = not in_list and any(names_secret(line) for line in nearest)
        if by_word and not may_follow and (settled := settled_end(held)):
            applied, begin = await self._judge(before if in_list else "", held[:settled], stage)
            if applied.blocked:
                return self._block(key, applied, stage)
            return self._show(key, applied.text[begin:], held[settled:])
        start = open_end(held, LONGEST)
        endless, unfinished = start is None, "" if start is None else held[start:]
        keep = LOOKBACK + len(unfinished)
        if not endless and last_word_start(held[:-keep]) < BURST:
            self._held[key] = held
            return ""
        if not (by_word or names_secret(before)):
            before = line if names_secret(held.partition("\n")[0]) else ""
        applied, begin = await self._judge(before, held.removesuffix(unfinished), stage)
        if applied.blocked:
            return self._block(key, applied, stage)
        checked = applied.text[begin:] + unfinished
        cut = last_word_start(checked[:-keep])
        if endless:
            cut = cut or max(0, len(checked) - LOOKBACK)
            end_is_masked = not checked.endswith(held[-8:])
            if end_is_masked:
                self._hidden.add(key)
        cut = outside_label(checked, cut)
        return self._show(key, checked[:cut], checked[cut:])

    async def _judge(self, before: str, text: str, stage: Stage) -> tuple[Applied, int]:
        """``text`` as it reads after what is on the screen, and where it begins in the result."""
        [applied] = await self.guard.check([before + text], stage)
        if not applied.text.startswith(before):
            [again] = await self.guard.check([before], stage)
            before = again.text
            [applied] = await self.guard.check([before + text], stage)
        blocked = [d.start for d in applied.decisions if d.action == "block"]
        if not applied.text.startswith(before) or any(at < len(before) for at in blocked):
            before = ""
            [applied] = await self.guard.check([text], stage)
        return applied, len(before)

    def _show(self, key: tuple[Any, ...], text: str, rest: str) -> str:
        self._shown[key] = end_of_stream(self._shown.get(key, "") + text, CONTEXT)
        self._held[key] = rest
        return text

    def _block(self, key: tuple[Any, ...], applied: Applied, stage: Stage) -> str:
        self._blocked.add(key)
        self._held.pop(key, None)
        return block_notice(applied.decisions, stage, self.guard.rules, for_display=True)

    def drop(self, key: tuple[Any, ...]) -> None:
        self._held.pop(key, None)
        self._shown.pop(key, None)
        self._hidden.discard(key)

    def drop_prefix(self, prefix: Any) -> None:
        for key in [k for k in {**self._held, **self._shown} if k[0] == prefix]:
            self.drop(key)
        self._blocked = {k for k in self._blocked if k[0] != prefix}

    async def message(self, message: BaseMessage) -> BaseMessage:
        """A copy of a finished message as it may be shown (AI: output; tool: tool_result)."""
        if isinstance(message, AIMessage):
            stage: Stage = "output"
        elif isinstance(message, ToolMessage):
            message = safe_tool_result(message)
            stage = "tool_result"
        else:
            return message
        content = message.content
        if isinstance(content, str):
            checked = await self.check(content, stage)
            return (
                message if checked == content else message.model_copy(update={"content": checked})
            )
        if isinstance(content, list):
            blocks: list[Any] = []
            changed = False
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                    text = await self.check(block["text"], stage)
                    if text != block["text"]:
                        block, changed = {**block, "text": text}, True
                blocks.append(block)
            return message.model_copy(update={"content": blocks}) if changed else message
        return message

    async def value(self, value: Any) -> Any:
        if isinstance(value, BaseMessage):
            return await self.message(value)
        if isinstance(value, dict):
            return {k: await self.value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [await self.value(v) for v in value]
        if isinstance(value, tuple):
            return tuple([await self.value(v) for v in value])
        return value

    async def strings(self, value: Any, stage: Stage) -> Any:
        """Every string leaf of a structure (tool input/output on the ``tools`` channel)."""
        if isinstance(value, str):
            return await self.check(value, stage)
        if isinstance(value, BaseMessage):
            return await self.message(value)
        if stage == "tool_result" and has_signed_link(value):
            return OMITTED
        if isinstance(value, dict):
            return {k: await self.strings(v, stage) for k, v in value.items()}
        if isinstance(value, list):
            return [await self.strings(v, stage) for v in value]
        return value


_DELTA_FIELDS: dict[str, tuple[str, Stage]] = {
    "text-delta": ("text", "output"),
    "reasoning-delta": ("reasoning", "output"),
    "tool-call-delta": ("args", "tool_args"),
}
_FINISH_FIELDS: dict[str, tuple[str, Stage]] = {
    "text": ("text", "output"),
    "reasoning": ("reasoning", "output"),
}


class GuardrailStreamTransformer(StreamTransformer):
    """Checks ``messages``, ``tools`` and ``values`` events before any built-in sees them."""

    before_builtins: ClassVar[bool] = True
    required_stream_modes: ClassVar[tuple[str, ...]] = ("messages", "tools", "values")

    def __init__(self, scope: tuple[str, ...] = (), *, guard: Any) -> None:
        super().__init__(scope)
        self.redactor = StreamRedactor(guard)

    def init(self) -> dict[str, Any]:
        return {}

    def process(self, event: Any) -> bool:  # pragma: no cover - the mux uses aprocess
        raise RuntimeError("guardrails run on the async agent API only")

    async def aprocess(self, event: Any) -> bool:
        method = event.get("method")
        params = event.get("params") or {}
        if method == "messages":
            await self._messages(params)
        elif method == "tools":
            await self._tools(params.get("data"))
        elif method == "values" and params.get("data") is not None:
            params["data"] = await self.redactor.value(params["data"])
        return True

    async def _messages(self, params: dict[str, Any]) -> None:
        data = params.get("data")
        if not isinstance(data, tuple) or len(data) != 2:
            return
        payload, metadata = data
        if isinstance(payload, BaseMessage):
            params["data"] = (await self.redactor.message(payload), metadata)
            return
        if not isinstance(payload, dict):
            return
        run_id = str((metadata or {}).get("run_id") or "")
        kind = payload.get("event")
        index = payload.get("index")
        if kind == "content-block-delta" and isinstance(index, int):
            delta = payload.get("delta")
            if isinstance(delta, dict) and delta.get("type") in _DELTA_FIELDS:
                field, stage = _DELTA_FIELDS[delta["type"]]
                text = delta.get(field)
                if isinstance(text, str) and text:
                    delta[field] = await self.redactor.feed((run_id, index, field), text, stage)
        elif kind == "content-block-finish" and isinstance(index, int):
            content = payload.get("content")
            if isinstance(content, dict):
                await self._finish(content, run_id, index)
        elif kind in {"message-finish", "error"}:
            self.redactor.drop_prefix(run_id)

    async def _finish(self, content: dict[str, Any], run_id: str, index: int) -> None:
        kind = content.get("type")
        if kind in _FINISH_FIELDS:
            field, stage = _FINISH_FIELDS[kind]
            text = content.get(field)
            if isinstance(text, str):
                content[field] = await self.redactor.check(text, stage)
            self.redactor.drop((run_id, index, field))
        elif kind in {"tool_call", "server_tool_call", "invalid_tool_call"}:
            if content.get("args") is not None:
                content["args"] = await self.redactor.strings(content["args"], "tool_args")
            self.redactor.drop((run_id, index, "args"))

    async def _tools(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        kind = data.get("event")
        call_id = data.get("tool_call_id") or ""
        if kind == "tool-started" and "input" in data:
            data["input"] = await self.redactor.strings(data["input"], "tool_args")
        elif kind == "tool-output-delta":
            delta = data.get("delta")
            if isinstance(delta, str) and delta:
                data["delta"] = await self.redactor.feed(("tool", call_id), delta, "tool_result")
            elif isinstance(delta, dict | list):
                data["delta"] = await self.redactor.strings(delta, "tool_result")
        elif kind == "tool-finished":
            for field in ("output", "content", "artifact"):
                if field in data:
                    data[field] = await self.redactor.strings(data[field], "tool_result")
            self.redactor.drop(("tool", call_id))
        elif kind == "tool-error":
            message = data.get("message")
            if isinstance(message, str):
                checked = await self.redactor.check(message, "tool_result")
                if isinstance(message, UnconfirmedEffectText):
                    checked = UnconfirmedEffectText("")
                elif isinstance(message, WriteFailureText):
                    checked = WriteFailureText.from_error(checked, message.outcome)
                data["message"] = checked
            self.redactor.drop(("tool", call_id))
