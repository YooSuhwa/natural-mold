"""A chat that waits for approval, kept as the bytes an earlier library set wrote.

Run ``python -m tests.agent_runtime.saved_approval <file>`` from ``backend`` with the library
set to keep. ``test_saved_approval_resume.py`` resumes each kept file with the current set.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.runtime_component_builder import build_agent

THREAD = "saved-approval"
CONFIG: Any = {"configurable": {"thread_id": THREAD}}
charged: list[int] = []


@tool
async def charge(amount: int) -> str:
    """Charge an amount."""
    charged.append(amount)
    return f"charged {amount}"


class _Model(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _Model:
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.tool_call_id != "deposit":
            reply = AIMessage("처리했습니다")
        else:
            call_id, amount = ("balance", 7) if isinstance(last, ToolMessage) else ("deposit", 3)
            call = {
                "name": "charge",
                "args": {"amount": amount},
                "id": call_id,
                "type": "tool_call",
            }
            reply = AIMessage("", tool_calls=[call])
        return ChatResult(generations=[ChatGeneration(message=reply)])


def agent(saver: InMemorySaver) -> Any:
    return build_agent(_Model(), [charge], "sys", checkpointer=saver, interrupt_on={"charge": True})


def _pack(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"bytes": base64.b64encode(value).decode()}
    if isinstance(value, dict):
        return {"items": [[_pack(k), _pack(v)] for k, v in value.items()]}
    if isinstance(value, tuple):
        return {"tuple": [_pack(item) for item in value]}
    return value


def _unpack(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    if "bytes" in value:
        return base64.b64decode(value["bytes"])
    if "tuple" in value:
        return tuple(_unpack(item) for item in value["tuple"])
    return {_unpack(k): _unpack(v) for k, v in value["items"]}


def load(path: Path) -> InMemorySaver:
    kept = json.loads(path.read_text())
    saver = InMemorySaver()
    for namespace, rows in _unpack(kept["storage"]).items():
        saver.storage[THREAD][namespace].update(rows)
    saver.writes.update(_unpack(kept["writes"]))
    saver.blobs.update(_unpack(kept["blobs"]))
    return saver


async def capture() -> str:
    saver = InMemorySaver()
    charged.clear()
    graph = agent(saver)
    first = {"messages": [HumanMessage("계약금 3원과 잔금 7원을 따로 결제해 줘", id="turn-1")]}
    state = await graph.ainvoke(first, CONFIG, durability="sync")
    assert state["__interrupt__"] and not charged
    pending = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "approve"}]}), CONFIG, durability="sync"
    )
    assert pending["__interrupt__"] and charged == [3]
    kept = {
        "versions": {
            name: version(name)
            for name in (
                "deepagents",
                "langgraph",
                "langchain",
                "langchain-core",
                "langgraph-checkpoint",
            )
        },
        "storage": _pack({k: dict(v) for k, v in saver.storage[THREAD].items()}),
        "writes": _pack({k: dict(v) for k, v in saver.writes.items()}),
        "blobs": _pack(dict(saver.blobs)),
    }
    return json.dumps(kept, indent=1) + "\n"


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(asyncio.run(capture()))
