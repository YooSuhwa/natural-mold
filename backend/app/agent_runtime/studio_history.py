"""Project completed studio turns into model input without rewriting the saved conversation."""

import json
import re
from pathlib import PurePosixPath

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from app.marketplace.document_skills import DOCUMENT_STUDIOS

_REFERENCE = "read_studio_reference"
_INSPECT = "inspect_saved_document"
_EXECUTE = "execute_in_skill"
_SAVE = re.compile(r"python scripts/prepare\.py --input draft-[g-v]{32}-[g-v]{64}")


def _publication(args: dict, content: str) -> str | None:
    command = args.get("command")
    directory = args.get("skill_directory")
    if (
        not isinstance(command, str)
        or not _SAVE.fullmatch(command)
        or not isinstance(directory, str)
    ):
        return None
    skill = PurePosixPath(directory).name
    if skill not in DOCUMENT_STUDIOS or len(content) > 4096:
        return None
    prefix, _, filename = content.partition("\n\nOUTPUT_FILES: ")
    if not filename.endswith("." + DOCUMENT_STUDIOS[skill]):
        return None
    try:
        result = json.loads(prefix)
    except (ValueError, RecursionError):
        return None
    if result != {"file": filename, "structure_checked": True, "published": True}:
        return None
    return skill


def _is_request(message: AnyMessage) -> bool:
    return (
        isinstance(message, HumanMessage)
        and not message.name
        and not message.additional_kwargs.get("lc_source")
    )


def for_next_request(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Shorten only results from earlier user turns. Keep IDs and all tool call pairs."""
    boundary = next((i for i in reversed(range(len(messages))) if _is_request(messages[i])), 0)
    if not boundary:
        return messages
    calls = {}
    guides: dict[str, list[int]] = {}
    snapshots: dict[str, int] = {}
    changes: dict[int, str] = {}
    for i, msg in enumerate(messages):
        if _is_request(msg):
            calls.clear()
            guides.clear()
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                if call.get("id") and call["name"] in {_REFERENCE, _EXECUTE, _INSPECT}:
                    calls[call["id"]] = call
        if (
            not isinstance(msg, ToolMessage)
            or msg.status != "success"
            or not isinstance(msg.content, str)
        ):
            continue
        match = calls.pop(msg.tool_call_id, None)
        if not match or match["name"] != msg.name:
            continue
        if msg.name == _INSPECT and len(msg.content) > 1024:
            prior = snapshots.get(msg.content)
            if prior is not None and prior < boundary:
                changes[prior] = "동일한 버전과 내용의 조회 결과가 뒤에 있습니다."
            snapshots[msg.content] = i
        elif i < boundary and msg.name == _REFERENCE and len(msg.content) > 1024:
            slug = match["args"].get("skill")
            if isinstance(slug, str) and slug in DOCUMENT_STUDIOS:
                guides.setdefault(slug, []).append(i)
        elif i < boundary and msg.name == _EXECUTE:
            skill = _publication(match["args"], msg.content)
            if skill:
                for earlier in guides.pop(skill, []):
                    changes[earlier] = (
                        "이전 문서의 안내는 read_studio_reference로 다시 읽을 수 있습니다."
                    )
    if not changes:
        return messages
    result = messages.copy()
    for i, notice in changes.items():
        result[i] = messages[i].model_copy(update={"content": notice})
    return result
