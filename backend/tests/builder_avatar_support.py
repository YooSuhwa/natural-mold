from __future__ import annotations

import json
import uuid
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.builder_v3 import graph as graph_module
from app.agent_runtime.builder_v3.nodes import phase6_avatar, phase7_save
from app.schemas.office_appearance import OfficeAppearance
from app.services.agent_avatar_upload import store_builder_avatar

SESSION_ID = "00000000-0000-0000-0000-000000000003"
SESSION_DEFAULT = {
    "tint": "#68c9a6",
    "shape": "normal",
    "top": "sprout",
    "head": "none",
    "face": "none",
    "neck": "bowtie",
    "hand": "none",
}
PROPOSED = {
    "tint": "#7cbcf0",
    "shape": "normal",
    "top": "sprout",
    "head": "beret",
    "face": "glasses",
    "neck": "scarf",
    "hand": "magnifier",
}
EDITED = {**PROPOSED, "head": "crown", "tint": "#f0d264"}
REASON = "디자인 작업을 하는 에이전트여서 베레모와 안경을 골랐습니다."


def base_state(**extra: Any) -> dict[str, Any]:
    return {
        "messages": [],
        "session_id": SESSION_ID,
        "intent": {
            "agent_name": "Designer",
            "agent_name_ko": "디자이너",
            "agent_description": "디자인 시안을 만드는 에이전트",
            "primary_task_type": "디자인",
            "use_cases": ["시안 만들기"],
        },
        "tools": [],
        "middlewares": [],
        "system_prompt": "You design.",
        "default_model_name": "",
        "current_phase": 6,
        **extra,
    }


def stub_builder(monkeypatch: Any, *answers: Any, existing: list[dict[str, str]] | None = None):
    queue = list(answers) or [{**PROPOSED, "reason": REASON}]
    tasks: list[str] = []

    async def choose(_system: str, task: str, **_kwargs: Any) -> Any:
        tasks.append(task)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def taken(_state: Any) -> list[dict[str, str]]:
        return list(existing or [])

    async def persist(_state: Any, _draft: Any) -> None:
        return None

    monkeypatch.setattr(phase6_avatar, "invoke_with_json_retry", choose)
    monkeypatch.setattr(phase6_avatar, "_existing_appearances", taken)
    monkeypatch.setattr(phase7_save, "_persist_session", persist)
    return tasks


async def store_upload(
    card_id: str, revision: int, appearance: dict[str, str], contents: bytes = b"png"
) -> str:
    return await store_builder_avatar(
        uuid.UUID(SESSION_ID),
        uuid.UUID(card_id),
        revision,
        OfficeAppearance.model_validate(appearance),
        1,
        contents,
    )


def confirm(card: dict[str, Any], upload_id: str | None, **override: Any) -> dict[str, Any]:
    return {
        "choice": "confirm",
        "card_id": card["card_id"],
        "proposal_revision": card["proposal_revision"],
        "appearance": card["appearance"],
        "upload_id": upload_id,
        "capture_version": 1 if upload_id else None,
        **override,
    }


def answer(choice: str, card: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "choice": choice,
        "card_id": card["card_id"],
        "proposal_revision": card["proposal_revision"],
        **extra,
    }


class BuilderDriver:
    def __init__(self) -> None:
        self.graph = graph_module.compile_graph(checkpointer=InMemorySaver())
        self.config: Any = {"configurable": {"thread_id": str(uuid.uuid4())}}

    async def seed(self, as_node: str, **extra: Any) -> None:
        await self.graph.aupdate_state(self.config, base_state(**extra), as_node=as_node)

    async def run(self, resume: Any = None) -> dict[str, Any]:
        if resume is None:
            return await self.graph.ainvoke(None, config=self.config)
        text = resume if isinstance(resume, str) else json.dumps(resume)
        return await self.graph.ainvoke(Command(resume=text), config=self.config)

    async def values(self) -> dict[str, Any]:
        return (await self.graph.aget_state(self.config)).values

    async def next_nodes(self) -> tuple[str, ...]:
        return tuple((await self.graph.aget_state(self.config)).next)

    @staticmethod
    def waiting(result: dict[str, Any]) -> dict[str, Any]:
        (pending,) = result["__interrupt__"]
        return pending.value

    async def open_cards(self, name: str = "avatar_proposal") -> list[dict[str, Any]]:
        messages = (await self.values()).get("messages") or []
        answered = {getattr(m, "tool_call_id", None) for m in messages}
        return [
            {"id": call["id"], **call["args"]}
            for message in messages
            for call in getattr(message, "tool_calls", None) or []
            if call["name"] == name and call["id"] not in answered
        ]
