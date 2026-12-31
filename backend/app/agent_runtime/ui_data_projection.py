"""Project tool results into ``moldy.ui_data`` events (memory_event_projection
pattern). chat-generative-ui-dev-plan §5.1.

Two producer paths:

1. **ui_type-carrying tools** — a tool whose name is in ``UI_DATA_TOOL_NAMES``
   (or the E2E demo tool when ``demo_enabled``) and whose JSON result carries
   ``ui_type`` is projected verbatim.
2. **Transformers (W2-4)** — tools in ``UI_DATA_TOOL_TRANSFORMERS`` whose raw
   results are NOT ui_data-shaped get an adapter that builds the payload. First
   real producer: ``execute_in_skill`` → ``terminal`` (stdout in a terminal
   card; the picture addresses for the model and the OUTPUT_FILES contract suffix
   are stripped — the skill pill renders file chips separately).

Contract: at most ONE payload per (tool_call, ui_type). The frontend dedup keys
on ``tc:<tool_call_id>:<type>`` (data-ui-events.ts) to collapse the same event
re-delivered across live/replay/re-synthesis, so a single tool result must not
yield two payloads of the same type under one tool_call_id.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Final

from pydantic import ValidationError

from app.agent_runtime import moldy_visuals
from app.config import settings
from app.schemas.ui_data import UIDataEvent

UI_DATA_TOOL_NAMES: Final[frozenset[str]] = frozenset()

DEMO_UI_DATA_TOOL_NAME: Final = "e2e_ui_data_demo"


def demo_ui_data_tool_name() -> str:
    return "visualize_data" if settings.e2e_capture_tour else DEMO_UI_DATA_TOOL_NAME


_TERMINAL_MAX_CHARS: Final = 6000

_OUTPUT_FILES_MARKER: Final = "\n\nOUTPUT_FILES:"
PICTURE_NOTE: Final = "답변에 이미지를 보여 줄 때는 다음을 그대로 적습니다: "


def _terminal_payload_from_execute_in_skill(result: str) -> list[dict[str, Any]]:
    text = result or ""
    for marker in (PICTURE_NOTE, _OUTPUT_FILES_MARKER):
        text = text.partition(marker)[0]
    text = text.strip("\n")
    if not text.strip():
        return []
    if len(text) > _TERMINAL_MAX_CHARS:
        text = text[:_TERMINAL_MAX_CHARS] + "\n…[truncated]"
    return [{"ui_type": "terminal", "lines": text}]


UI_DATA_TOOL_TRANSFORMERS: Final[dict[str, Callable[[str], list[dict[str, Any]]]]] = {
    "execute_in_skill": _terminal_payload_from_execute_in_skill,
    moldy_visuals.NAME: moldy_visuals.project,
}


def _ui_type_payloads(
    tool_name: str,
    result: str,
    *,
    demo_enabled: bool,
) -> list[dict[str, Any]]:
    recognized = tool_name in UI_DATA_TOOL_NAMES or (
        demo_enabled and tool_name in (DEMO_UI_DATA_TOOL_NAME, demo_ui_data_tool_name())
    )
    if not recognized:
        return []
    try:
        parsed = json.loads(result)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(parsed, dict) or "ui_type" not in parsed:
        return []
    return [parsed]


def ui_data_from_tool_result(
    tool_name: str,
    result: str,
    *,
    tool_call_id: str | None,
    demo_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Project a tool result (JSON string or raw text) into ui_data payloads.

    ``demo_enabled`` (gated on ``e2e_scripted_model_enabled`` at the call site)
    additionally recognizes the E2E demo tool. Transformer tools
    (``UI_DATA_TOOL_TRANSFORMERS``) are always active — they adapt real tool
    output into a typed payload. Anything else projects nothing.
    """

    transformer = UI_DATA_TOOL_TRANSFORMERS.get(tool_name)
    if transformer is not None:
        raw_payloads = transformer(result)
    else:
        raw_payloads = _ui_type_payloads(tool_name, result, demo_enabled=demo_enabled)

    events: list[dict[str, Any]] = []
    for parsed in raw_payloads:
        props = {key: value for key, value in parsed.items() if key != "ui_type"}
        try:
            event = UIDataEvent(type=parsed["ui_type"], tool_call_id=tool_call_id, props=props)
        except ValidationError:
            continue
        events.append(event.model_dump(mode="json"))
    return events
