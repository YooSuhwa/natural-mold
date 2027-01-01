"""Stop a run that keeps repeating what it already did and learns nothing new.

A step is one model answer that calls tools, together with their results. It is a repeat when the
same calls with the same results are already there in the current turn, right before it or further
back: a model told to change something often tries one other thing and then goes back. The steps
are read from the checkpointed messages of the turn and not from memory, so a restart, a resume
after an approval and another worker all count the same way.

After two repeats in a row the model is told so in its next request only. At ``STOP_AT`` the run
ends as failed, and any step with a new call or a new result starts the count again. Waiting for
work that is still going on gets no notice and a higher limit: a tool or an input that waits, or a
short result that says so (``pending``, ``processing``, "진행 중"). A long result is data that may
hold such a word anywhere.

A step whose calls were all refused before they ran is the same step whatever it called: another
tool or another input gets the same answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from app.agent_runtime.claude_cache_marks import NOTICE_NAME
from app.agent_runtime.moldy_refused_calls import was_refused

NOTICE_AT: Final = 3
STOP_AT: Final = 10
WAITING_STOP_AT: Final = 60
LOOK_BACK: Final = 180
WAITING_RESULT_MAX: Final = 500
_WAIT_TOOLS: Final = frozenset({"check_async_task", "list_async_tasks"})
_WAIT_NAME: Final = re.compile(r"(^|[_\-.])(wait|sleep|poll|monitor)([_\-.]|$)", re.IGNORECASE)
_WAIT_INPUT: Final = re.compile(r"\bsleep\s+\d|\bsleep\(\s*\d|setTimeout\(")
_WAITING: Final = re.compile(
    r"\b(pending|queued|running|processing|in[ _-]?progress|not[ _]ready|waiting)\b"
    r"|대기 중|진행 중|처리 중|생성 중|준비 중",
    re.IGNORECASE,
)
_NOTICE: Final = (
    "최근 도구 호출 {count}번이 이번 요청에서 이미 한 호출과 입력도 결과도 같았습니다. "
    "사용자가 횟수를 정해 같은 일을 시켰으면 그 횟수까지만 이어 가세요. 아니면 이미 한 호출로 "
    "돌아가지 말고, 다른 도구나 다른 입력으로 알아낼 수 있는지 먼저 확인하세요. 더 해 볼 방법이 "
    "없으면 지금까지 얻은 결과로 답하세요. 시간이 지나야 바뀌는 일이면 지금 상태와 나중에 다시 "
    "확인해야 한다는 점을 사용자에게 알리고 마치세요. 계속 되풀이하면 실행이 중단됩니다."
)
_REFUSED_NOTICE: Final = (
    "이번 답변에서는 최근에 부른 도구들을 쓸 수 없어 모두 실행하지 않았습니다. 입력을 바꾸거나 "
    "비슷한 도구들을 불러도 결과는 같습니다. 지금까지 얻은 결과로 답하세요. 계속 부르면 실행이 "
    "중단됩니다."
)

_SAVED: Final = re.compile(
    r"\ATool result too large, the result of this tool call \S+ was saved in the filesystem "
    r"at this path: \S+"
)

type Outcome = tuple[str, list[Any]] | None
type Step = tuple[tuple[str, str, Outcome], ...]
_REFUSED: Final[Step] = (("", "", None),)


class RepeatedStepsError(RuntimeError):
    code = "repeated_steps"

    def __init__(self) -> None:
        super().__init__("같은 작업을 되풀이해 실행을 멈췄습니다.")


def _outcome(result: ToolMessage) -> Outcome:
    """The text and the other blocks of a result, ``None`` for a failed call. What differs on
    every call is left out: the id of a block (all MCP results have one), and the file that
    keeps a long result."""
    if result.status == "error":
        return None
    blocks = result.content if isinstance(result.content, list) else []
    rest = [
        {key: value for key, value in block.items() if key != "id"}
        for block in blocks
        if isinstance(block, dict) and block.get("type") != "text"
    ]
    return _SAVED.sub("", str(result.text)), rest


def latest_steps(messages: Sequence[AnyMessage], limit: int) -> list[Step]:
    """The finished tool steps after the last user message, the latest first. A failed call
    counts as the same failure however its text is worded."""
    steps: list[Step] = []
    results: dict[str, ToolMessage] = {}
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            results[message.tool_call_id] = message
        elif isinstance(message, HumanMessage) or len(steps) == limit:
            break
        elif isinstance(message, AIMessage) and message.tool_calls:
            step = []
            ran = False
            for call in message.tool_calls:
                result = results.get(call["id"] or "")
                if result is None:
                    return steps
                args = json.dumps(call["args"], sort_keys=True, ensure_ascii=False, default=str)
                step.append((call["name"], args, _outcome(result)))
                ran |= not was_refused(result)
            steps.append(tuple(sorted(step, key=lambda item: item[:2])) if ran else _REFUSED)
            results = {}
    return steps


def repeats(steps: Sequence[Step]) -> int:
    """How many steps in a row, up to the latest, were already there in this turn. The step they
    started from counts too: the same call three times in a row is three."""
    count = 0
    while count < len(steps) and steps[count] in steps[count + 1 :]:
        count += 1
    return count + 1


def _waits(steps: Sequence[Step]) -> bool:
    return any(
        name in _WAIT_TOOLS
        or _WAIT_NAME.search(name)
        or _WAIT_INPUT.search(args)
        or (outcome is not None and _says_waiting(outcome[0]))
        for step in steps
        for name, args, outcome in step
    )


def _says_waiting(result: str) -> bool:
    return len(result) <= WAITING_RESULT_MAX and _WAITING.search(result) is not None


class RepeatedStepsGuard(AgentMiddleware):
    """Checks right before the request is sent: a hook of its own would add a graph step, and
    with it one more saved checkpoint, to every model call. It sits outside the retries."""

    def _request(self, request: ModelRequest) -> ModelRequest:
        steps = latest_steps(request.state["messages"], LOOK_BACK)
        count = repeats(steps)
        if count < NOTICE_AT:
            return request
        again = steps[: count - 1]
        waiting = _waits(again)
        if count >= (WAITING_STOP_AT if waiting else STOP_AT):
            raise RepeatedStepsError
        if waiting:
            return request
        refused = all(step == _REFUSED for step in again)
        said = _REFUSED_NOTICE if refused else _NOTICE.format(count=count - 1)
        notice = HumanMessage(content=said, name=NOTICE_NAME)
        return request.override(messages=[*request.messages, notice])

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        return handler(self._request(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return await handler(self._request(request))
