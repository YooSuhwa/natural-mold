"""Validate model output before any draft mutations or approvals run."""

from pathlib import PurePosixPath

from langchain_core.messages import AIMessage, SystemMessage


def draft_failure(message: AIMessage) -> str | None:
    if any(c.get("name") in {"write_file", "edit_file"} for c in message.invalid_tool_calls):
        return "작성 요청이 잘렸습니다. 실행되지 않았습니다. 짧게 나눠 작성하세요."
    paths = set()
    for call in message.tool_calls:
        if call["name"] not in {"write_file", "edit_file"}:
            continue
        path = call["args"].get("file_path")
        if not isinstance(path, str) or "/.moldy-work/" not in path:
            continue
        key = PurePosixPath(path)
        if key in paths:
            return "일괄 변경을 실행하지 않았습니다. 같은 파일은 한 번에 하나씩 수정하세요."
        paths.add(key)
    return None


def deferred_edits(message: AIMessage) -> set[str]:
    if message.invalid_tool_calls:
        return set()
    ids: set[str] = set()
    delayed: set[str] = set()
    paths: set[PurePosixPath] = set()
    for call in message.tool_calls:
        path = call["args"].get("file_path")
        identifier = call.get("id")
        if (
            call["name"] != "edit_file"
            or not identifier
            or identifier in ids
            or not isinstance(path, str)
            or "/.moldy-work/" not in path
        ):
            return set()
        ids.add(identifier)
        key = PurePosixPath(path)
        if key in paths:
            delayed.add(identifier)
        paths.add(key)
    return delayed


async def respond(request, handler):
    result = await handler(request)
    for attempt in range(2):
        messages = getattr(result, "result", ())
        if len(messages) != 1 or not isinstance(messages[0], AIMessage):
            return result
        problem = draft_failure(messages[0])
        if not problem:
            return result
        if attempt:
            if deferred_edits(messages[0]):
                return result
            raise ValueError(
                "초안 작성 요청을 복구하지 못해 저장하지 않았습니다. 마지막 저장본은 유지됩니다."
            )
        prior = request.system_message
        blocks = (
            []
            if prior is None
            else ([prior.content] if isinstance(prior.content, str) else list(prior.content))
        )
        system = SystemMessage(content=[*blocks, {"type": "text", "text": problem}])
        result = await handler(request.override(system_message=system))
    return result
