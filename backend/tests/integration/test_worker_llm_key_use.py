"""A whole web chat in the worker leaves the official model key to the authorization server."""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select, update

from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.config import settings
from app.credentials import boundary
from app.credentials.creation import CredentialCreation
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.agent import Agent
from app.models.message_event import MessageEvent
from app.services import agent_execution_acceptance as acceptance
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, create_test_credential
from tests.integration.chat_run_support import open_chat

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
KEY = "sk-proj-" + "a1B2-c3D4_e5F6" * 4


@pytest.fixture
def from_the_web(monkeypatch: pytest.MonkeyPatch) -> None:
    accept = acceptance._accept_execution

    async def with_receipt(db: Any, asked: Any, proof: Any) -> Any:
        accepted = await accept(db, asked, proof)
        db.add(
            AgUiCommandReceipt(
                conversation_id=asked.conversation_id,
                user_id=asked.context.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                request_digest="0" * 64,
                public_run_id="web-run",
                run_id=accepted.run_id,
            )
        )
        await db.flush()
        return accepted

    monkeypatch.setattr(acceptance, "_accept_execution", with_receipt)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []
    decrypt = boundary.credential_service.decrypt_with_external

    async def spy(source: Any) -> dict[str, Any]:
        names.append(source.name)
        return await decrypt(source)

    monkeypatch.setattr(boundary.credential_service, "decrypt_with_external", spy)
    return names


@pytest.mark.parametrize("leased", [False, True], ids=["graph", "lease"])
async def test_a_web_chat_ends_without_opening_the_official_model_key(
    monkeypatch: pytest.MonkeyPatch, from_the_web: None, opened: list[str], leased: bool
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    async with open_chat(monkeypatch) as chat:
        async with chat.sessions() as db:
            saved = await create_test_credential(
                db, CredentialCreation("openai", "official", {"api_key": KEY}), chat.context
            )
            await db.execute(
                update(Agent).where(Agent.id == chat.agent_id).values(llm_credential_id=saved.id)
            )
            await db.commit()
        if leased:
            await chat.use_leases()
        chat.script([AIMessage(f"저장한 키는 {KEY}입니다.")])
        run = await chat.start()
        async with chat.sessions() as db:
            shown = await db.scalar(
                select(MessageEvent.ag_ui_display).where(
                    MessageEvent.assistant_msg_id == str(run.id)
                )
            )
    assert run.status == "completed"
    assert opened == []
    if leased:
        text = json.dumps(shown, ensure_ascii=False)
        assert "저장한 키는 " in text and "입니다." in text
        assert not any(KEY[i : i + 8] in text for i in range(len(KEY) - 7))
