"""Identify the synthetic version at the real provider boundary without retaining any prompt."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from langchain_core.messages import BaseMessage


PROBE_MARKERS = ("violet lantern original", "orange umbrella revision", "sunflower draft later")
PROBE_EMAILS = (
    "first.revision@example.invalid",
    "second.revision@example.invalid",
    "third.revision@example.invalid",
)
HOLD = "hold-r19-original"


def record_retry_input(
    directory: Path, messages: Sequence[BaseMessage], record: Callable[[str, int], None]
) -> None:
    last = next((message for message in reversed(messages) if message.type == "human"), None)
    if last is None:
        return
    content = str(last.content)
    matches = [version for version, tag in enumerate(PROBE_MARKERS, 1) if tag in content]
    if not matches:
        return
    if (
        len(matches) != 1
        or "[이메일]" not in content
        or any(address in str(message.content) for message in messages for address in PROBE_EMAILS)
    ):
        record("r19_invalid_input", 0)
        return
    version = matches[0]
    record("r19_model_input", version)
    # Hold the original provider invocation while independent HTTP requests edit and reissue it.
    # Fail the trial on timeout even if the observer's owner is interrupted before unlinking.
    flag = directory / HOLD
    if version == 1 and flag.exists():
        deadline = time.monotonic() + 80
        while flag.exists():
            if time.monotonic() >= deadline:
                record("r19_barrier_timeout", 0)
                break
            time.sleep(0.05)
