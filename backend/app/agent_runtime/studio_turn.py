"""Validate model output before any draft mutations or approvals run."""

import asyncio
import shlex
from pathlib import PurePosixPath

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from app.agent_runtime.stream_error_messages import PublicRunError
from app.skills.studio_review import COMPOSE_TOOL, review_withheld


def _withheld_review(args: list[str], history) -> bool:
    if len(args) != 4 or args[1:3] != ["scripts/prepare.py", "--input"]:
        return False
    target = PurePosixPath(args[3]).name
    if not target.startswith("draft-"):
        return False
    key = target.split("-")[1]
    return review_withheld(key, history)


def draft_failure(message: AIMessage, history=()) -> str | None:
    if any(
        c.get("name") in {"write_file", "edit_file", COMPOSE_TOOL}
        for c in message.invalid_tool_calls
    ):
        return "작성 요청이 잘렸습니다. 실행되지 않았습니다. 짧게 나눠 작성하세요."
    paths = set()
    for call in message.tool_calls:
        if call["name"] == "execute_in_skill":
            command = call["args"].get("command")
            if isinstance(command, str):
                try:
                    args = shlex.split(command)
                except ValueError:
                    return "명령을 실행하지 않았습니다. 따옴표와 파일 이름을 확인하세요."
                if _withheld_review(args, history):
                    return (
                        "미완성 초안은 실행하지 않았습니다. 받은 draft를 base에 넣고 "
                        "compose_studio_draft로 이어 쓰세요. 요청한 내용을 모두 작성한 뒤 "
                        "저장 단계를 포함한 마지막 호출에 complete=true를 지정하세요. "
                        "반환된 command가 있을 때만 그대로 실행하세요."
                    )
                if PurePosixPath(
                    str(call["args"].get("skill_directory"))
                ).name == "diagram-design" and any(arg in {"&&", "||", ";", "|"} for arg in args):
                    return (
                        "도식 스크립트는 한 번에 하나씩 실행하세요. PNG 제작은 "
                        "compose_studio_draft(kind='diagram', title=제목, code=HTML)의 "
                        "반환 명령 한 번으로 검사와 내보내기를 함께 진행합니다."
                    )
                if args and (
                    PurePosixPath(args[0]).name == "grep"
                    or (
                        PurePosixPath(args[0]).name in {"python", "node"}
                        and len(args) > 1
                        and args[1].startswith("-")
                    )
                ):
                    return (
                        "실행하지 않았습니다. 검색은 read_file의 offset과 limit을 사용하세요. "
                        "스킬에서 제공하는 스크립트만 실행하고 사진은 저장된 이름을 사용하세요."
                    )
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


def predecessors(message: AIMessage) -> dict[str, str]:
    if message.invalid_tool_calls:
        return {}
    ids: set[str] = set()
    reads: set[PurePosixPath] = set()
    previous: dict[str, str] = {}
    paths: dict[PurePosixPath, str] = {}
    for call in message.tool_calls:
        path = call["args"].get("file_path")
        identifier = call.get("id")
        if not identifier or identifier in ids or not isinstance(path, str):
            return {}
        ids.add(identifier)
        key = PurePosixPath(path)
        if ".." in key.parts:
            return {}
        if call["name"] == "read_file":
            reads.add(key)
            continue
        if call["name"] != "edit_file" or "/.moldy-work/" not in path:
            return {}
        if key in paths:
            previous[identifier] = paths[key]
        paths[key] = identifier
    return {} if reads.intersection(paths) else previous


def defer_edits(message: AIMessage, prior: dict[str, str]) -> AIMessage:
    """Deep Agents checks the entire model turn for duplicates before writing."""
    kept = [c for c in message.tool_calls if c["id"] not in prior]
    extras = dict(message.additional_kwargs)
    extras["moldy_deferred_edits"] = [c["id"] for c in kept if c["id"] in prior.values()]
    if isinstance(extras.get("tool_calls"), list):
        extras["tool_calls"] = [
            c for c in extras["tool_calls"] if not isinstance(c, dict) or c.get("id") not in prior
        ]
    content = message.content
    if isinstance(content, list):
        content = [
            block
            for block in content
            if not (
                isinstance(block, dict)
                and block.get("type") in {"tool_use", "tool_call", "function_call"}
                and (block.get("call_id") or block.get("id")) in prior
            )
        ]
    return message.model_copy(
        update={"tool_calls": kept, "additional_kwargs": extras, "content": content}
    )


class DraftOrder:
    def __init__(self):
        self.results: dict[tuple[str, str], asyncio.Future[bool]] = {}

    async def dispatch(self, request, handler):
        messages = request.state.get("messages", ())
        issuer = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        identifier = request.tool_call.get("id")
        if issuer is None or not identifier:
            return await handler(request)
        deferred = issuer.additional_kwargs.get("moldy_deferred_edits")
        if isinstance(deferred, list) and identifier in deferred:
            reply = await handler(request)
            if isinstance(reply, ToolMessage) and isinstance(reply.content, str):
                return reply.model_copy(
                    update={
                        "content": reply.content + "\n같은 파일의 후속 변경은 실행하지 않았습니다. "
                        "현재 내용을 확인한 뒤 남은 수정을 한 번에 하나씩 다시 요청하세요."
                    }
                )
            return reply

        prior = predecessors(issuer)
        if identifier not in prior and identifier not in prior.values():
            return await handler(request)
        turn = issuer.id or str(id(issuer))
        key = (turn, identifier)
        blocked = ToolMessage(
            content=(
                "앞선 수정이 확인되지 않아 이 변경은 실행하지 않았습니다. "
                "현재 내용을 확인한 후 남은 변경을 한 번에 하나씩 요청하세요."
            ),
            status="error",
            name="edit_file",
            tool_call_id=identifier,
        )
        if key in self.results:
            return blocked
        result = self.results[key] = asyncio.get_running_loop().create_future()
        success = False
        try:
            source = next(c for c in issuer.tool_calls if c["id"] == identifier)
            if source["args"].get("file_path") != request.tool_call["args"].get("file_path"):
                return blocked
            if identifier in prior:
                earlier = self.results.get((turn, prior[identifier]))
                if earlier is None or not await asyncio.shield(earlier):
                    return blocked
            reply = await handler(request)
            success = (
                isinstance(reply, ToolMessage)
                and reply.status == "success"
                and isinstance(reply.content, str)
                and reply.content.startswith("Successfully replaced ")
            )
            return reply
        finally:
            result.set_result(success)


async def respond(request, handler):
    result = await handler(request)
    for attempt in range(2):
        messages = getattr(result, "result", ())
        if len(messages) != 1 or not isinstance(messages[0], AIMessage):
            return result
        problem = draft_failure(messages[0], getattr(request, "messages", ()))
        if not problem:
            return result
        if attempt:
            if prior_edits := predecessors(messages[0]):
                result.result = [defer_edits(messages[0], prior_edits)]
                return result
            raise PublicRunError(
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
