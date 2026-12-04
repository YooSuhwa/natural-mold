"""Identify redacted R13 inputs at the provider boundary without retaining any prompt."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from langchain_core.messages import BaseMessage


ORIGINAL = "amber sundial brief"
SUPPLEMENT = "jade notebook supplement"
EMAILS = ("initial.r13@example.invalid", "followup.r13@example.invalid")


def record_followup_input(
    messages: Sequence[BaseMessage], record: Callable[[str, int], None]
) -> None:
    latest = next((m for m in reversed(messages) if m.type == "human"), None)
    if latest is None:
        return
    body = str(latest.content)
    if ORIGINAL not in body and SUPPLEMENT not in body:
        return
    unsafe = any(raw in str(message.content) for message in messages for raw in EMAILS)
    if unsafe or "[이메일]" not in body:
        record("r13_invalid_input", 0)
        return
    record("r13_model_input", 2 if SUPPLEMENT in body else 1)
