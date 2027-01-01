"""A web chat on the real run path, answered by Claude's wire format and kept request by request.

Each question gets a tool call and then an answer, both with thinking, unless ``script`` says
otherwise.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
from httpx import AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime import checkpointer
from app.agent_runtime.identity import make_agent_runtime_name
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import Tenant
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.services.ag_ui_fork_checkpoints import _load_checkpoint_messages
from app.services.conversation_run_worker import get_run_task_registry
from tests.anthropic_wire import THINKING, AnthropicWire, direct_claude, text, tool_use
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import (
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.claude_requests import Request, signed
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_conversation_gate_web_input_shapes import _publish_policy

type Answer = Sequence[dict[str, Any]]


class ChatWire(AnthropicWire):
    """Calls a tool for a question and answers once the result is there."""

    def __init__(self) -> None:
        super().__init__()
        self.script: list[Answer] = []
        self.meanwhile: dict[int, Callable[[], Awaitable[None]]] = {}
        """What happens while the request of that number is answered."""

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:  # type: ignore[override]
        number = len(self.requests)
        reply = self.script.pop(0) if self.script else None
        self.answers = [*self.answers, signed(reply or self._usual(request, number), number)]
        answer = super().__call__(request)
        if step := self.meanwhile.get(number):
            await step()
        return answer

    def _usual(self, request: httpx2.Request, number: int) -> Answer:
        if b'"tool_result"' in request.content.rsplit(b'"role"', 1)[-1]:
            return [THINKING, text(f"답변 {number}")]
        return [THINKING, tool_use("current_datetime", {}, f"toolu_{number:02d}")]


def _approval(tools: Sequence[str]) -> dict[str, Any]:
    interrupt_on = dict.fromkeys(tools, True)
    return {"type": "human_in_the_loop", "params": {"interrupt_on": interrupt_on}}


@dataclass
class ClaudeChat:
    client: AsyncClient
    id: uuid.UUID
    agent_id: uuid.UUID
    saver: InMemorySaver
    wire: ChatWire
    questions: dict[str, str] = field(default_factory=dict)
    """The id that each question was sent with."""

    @property
    def requests(self) -> list[Request]:
        return self.wire.requests

    async def post(self, **body: Any) -> Response:
        path = f"/api/conversations/{self.id}/ag-ui/runs"
        sent = await self.client.post(path, json=ag_ui_run_input(self.id, **body))
        assert sent.status_code == 200, sent.text
        return sent

    async def ask(self, question: str, **moldy: Any) -> ConversationRun:
        ident = self.questions[question] = str(uuid.uuid4())
        props = {"forwardedProps": {"moldy": moldy}} if moldy else {}
        await self.post(messages=[{"id": ident, "role": "user", "content": question}], **props)
        return await self.last_run()

    async def edit(self, question: str, new: str) -> ConversationRun:
        """Asks ``new`` instead of ``question``."""
        head, _, before = await self._around(question)
        return await self.ask(new, operation="edit", checkpointId=before, expectedHead=head)

    async def regenerate(self, question: str) -> ConversationRun:
        """Answers ``question``, the last one, again."""
        head, asked, _ = await self._around(question)
        moldy = {"operation": "regenerate", "checkpointId": asked, "expectedHead": head}
        await self.post(messages=[], forwardedProps={"moldy": moldy})
        return await self.last_run()

    async def resume(self, *decisions: dict[str, Any]) -> ConversationRun:
        waiting = [
            stop.id
            async for row in self.saver.alist(self._thread)
            for _, channel, stops in row.pending_writes or []
            if channel == "__interrupt__"
            for stop in stops
        ]
        answer = {"interruptId": waiting[0], "status": "resolved"}
        answer["payload"] = {"decisions": list(decisions)}
        await self.post(messages=[], resume=[answer])
        return await self.last_run()

    async def add_helper(self, *asks_before: str) -> str:
        """The name to call a linked agent by, which asks before it uses these tools."""
        async with TestSession() as db:
            parent = await db.get_one(Agent, self.agent_id)
            key = await create_test_credential(
                db,
                CredentialCreation("anthropic", "Claude", {"api_key": "sk-ant-fixture"}),
                unit_context(TEST_USER_ID),
            )
            helper = Agent(
                org_id=parent.org_id,
                tenant_id=parent.tenant_id,
                user_id=parent.user_id,
                name="자료 조사",
                description="자료를 찾습니다.",
                system_prompt="당신은 자료를 찾는 도우미입니다.",
                model_id=parent.model_id,
                llm_credential_id=key.id,
                middleware_configs=[_approval(asks_before)] if asks_before else [],
            )
            db.add(helper)
            await db.flush()
            link = AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=helper.id, position=0)
            db.add(link)
            await db.commit()
            return make_agent_runtime_name(helper.id)

    async def ask_before(self, *tools: str) -> None:
        async with TestSession() as db:
            agent = await db.get_one(Agent, self.agent_id)
            agent.middleware_configs = [_approval(tools)] if tools else []
            await db.commit()

    async def protect(self, on_detection: DetectionAction) -> None:
        """Personal data is checked from now on, and hidden or refused."""
        async with TestSession() as db:
            rules = ConversationGateConfig(web_mode="enforce", on_detection=on_detection)
            await _publish_policy(db, rules)

    async def runs(self) -> list[ConversationRun]:
        async with TestSession() as db:
            rows = await db.scalars(
                select(ConversationRun)
                .where(ConversationRun.conversation_id == self.id)
                .order_by(ConversationRun.created_at)
            )
            return list(rows)

    async def last_run(self) -> ConversationRun:
        """The newest run, once none works or still saves what follows its status.

        A goal starts more runs by itself.
        """
        async with asyncio.timeout(30):
            while True:
                working = get_run_task_registry().active_run_ids()
                runs = await self.runs()
                if not any(run.is_active or run.id in working for run in runs):
                    assert runs[-1].status in ("completed", "interrupted"), runs[-1].error_code
                    return runs[-1]
                await asyncio.sleep(0.02)

    async def stored(self) -> list[Any]:
        """The messages of the current branch as the checkpoint keeps them."""
        return (await self._checkpoints())[0][1]

    @property
    def _thread(self) -> Any:
        return {"configurable": {"thread_id": str(self.id), "checkpoint_ns": ""}}

    async def _checkpoints(self) -> list[tuple[str, list[Any]]]:
        """Each checkpoint with its messages, the newest first."""
        ids = [row.checkpoint["id"] async for row in self.saver.alist(self._thread)]
        return [
            (
                ident,
                await _load_checkpoint_messages(self.saver, str(self.id), TEST_TENANT_ID, ident),
            )
            for ident in ids
        ]

    async def _around(self, question: str) -> tuple[str, str, str]:
        """The newest checkpoint, the one that ends with ``question`` and the one before it."""
        rows = await self._checkpoints()
        asked, said = next(row for row in rows if row[1] and row[1][-1].content == question)
        earlier = [message.id for message in said[:-1]]
        before = next(row[0] for row in rows if [one.id for one in row[1]] == earlier)
        return rows[0][0], asked, before


def summarize_at(monkeypatch: pytest.MonkeyPatch, messages: int, keep: int) -> None:
    """A chat of ``messages`` messages is summarized and keeps the last ``keep`` ones."""
    never = {"trigger": ("messages", 900), "keep": ("messages", 900)}

    def limits(_model: Any) -> dict[str, Any]:
        return {
            "trigger": ("messages", messages),
            "keep": ("messages", keep),
            "truncate_args_settings": never,
            "reuse_agent_prompt": False,
        }

    for module in ("runtime_agent_builder", "runtime_summarization_policy"):
        monkeypatch.setattr(f"app.agent_runtime.{module}.compute_summarization_defaults", limits)


def keep_chats_here(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> InMemorySaver:
    """Needs ``completed_local_run``, so a request ends together with its run."""
    saver = checkpointer._checkpointer
    assert isinstance(saver, InMemorySaver)
    for module in ("runtime_component_builder", "runtime_config"):
        monkeypatch.setattr(f"app.agent_runtime.{module}._DATA_DIR", tmp_path / "data")
    for module in ("database", "agent_runtime.runtime.usage_guard", "agent_runtime.tools.memory"):
        monkeypatch.setattr(f"app.{module}.async_session", TestSession)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))

    async def key(*_: object, **__: object) -> str:
        return "sk-ant-fixture"

    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent", key
    )
    return saver


@asynccontextmanager
async def open_claude_chat(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    model: str = "claude-opus-5-6",
    prompt: str = "당신은 보고서를 돕는 도우미입니다.",
    middleware: Sequence[dict[str, Any]] = (),
) -> AsyncIterator[ClaudeChat]:
    saver = keep_chats_here(monkeypatch, tmp_path)
    chat_id = await seed_conversation_with_agent(
        system_prompt=prompt,
        model_provider="anthropic",
        model_name=model,
        model_display_name="Claude",
    )
    async with TestSession() as db:
        agent_id = (await db.get_one(Conversation, chat_id)).agent_id
        assert agent_id
        (await db.get_one(Agent, agent_id)).middleware_configs = list(middleware)
        for row in await db.scalars(select(Model)):
            row.context_window = 1_000_000
        (await db.get_one(Tenant, TEST_TENANT_ID)).settings = {"kind": "personal"}
        await db.commit()
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        yield ClaudeChat(client, chat_id, agent_id, saver, wire)
