"""The builders and the settings assistant start with a run ID made from the conversation ID."""

from functools import partial
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.ingress import inspect_public_run_id
from app.conversation_gate.policy import current_web_ingress_policy
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import assistant_conversation, chat_service
from app.services.system_credential_resolver import ResolvedSystemModel
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.skill_builder_test_helpers import configure_system_llm
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import _run_frames
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_conversations_router import scripted_chat as scripted_chat

Builder = Literal["skill-builder", "agent-builder", "assistant"]
CONVERSATIONS: dict[Builder, str] = {
    "skill-builder": "10a3d6b2-aa05-411a-b271-5945795e8229",
    "agent-builder": "c9287fa3-f726-524b-a2d5-c281f49cd3da",
    "assistant": "c91811f7-d748-596c-aa31-9df8754bb567",
}


async def _open(client: AsyncClient, db: AsyncSession, kind: Builder, patch: Any) -> str:
    seeded = await db.get(Conversation, await seed_conversation_with_agent())
    assert seeded is not None
    await configure_system_llm(db)
    if kind == "skill-builder":
        create = partial(
            chat_service.create_conversation, conversation_id=UUID(CONVERSATIONS[kind])
        )
        patch.setattr(chat_service, "create_conversation", create)
        made = await client.post(
            "/api/skill-builder", json={"mode": "create", "user_request": "Fixture skill"}
        )
        assert made.status_code == 201, made.text
    elif kind == "agent-builder":
        started = await client.post(
            "/api/builder",
            json={
                "user_request": "Build an agent",
                "client_request_id": "3f665ede-f106-47ce-81fc-069e7a609683",
            },
        )
        assert started.status_code == 201, started.text
        made = await client.put(f"/api/builder/{started.json()['id']}/conversation")
        assert made.status_code == 200, made.text
    else:

        async def model(*_args: Any, **_kwargs: Any) -> ResolvedSystemModel:
            return ResolvedSystemModel("openai", "assistant-fixture", "test-api-key", None)

        patch.setattr(assistant_conversation, "resolve_system_model", model)
        source = await db.get(Agent, seeded.agent_id)
        assert source is not None
        target = Agent(
            id=UUID("c0bbe6ed-8614-4504-a8ee-65a123a9a9da"),
            **{
                field: getattr(source, field)
                for field in ("org_id", "tenant_id", "user_id", "name", "system_prompt", "model_id")
            },
        )
        db.add(target)
        await db.commit()
        made = await client.put(f"/api/agents/{target.id}/assistant/conversation/settings")
        assert made.status_code == 200, made.text
    return str(made.json()["conversation_id"])


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("kind", list(CONVERSATIONS))
async def test_the_first_request_runs_in_a_company_with_protection_on(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    scripted_chat: list[Any],
    kind: Builder,
    action: Literal["redact", "block"],
) -> None:
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    conversation_id = await _open(client, db, kind, monkeypatch)
    assert conversation_id == CONVERSATIONS[kind]
    await _publish_policy(
        db,
        ConversationGateConfig(web_mode="enforce", prohibit_original=True, on_detection=action),
    )
    run_id = f"{kind}-initial:{conversation_id}"
    policy = await current_web_ingress_policy(db, TEST_TENANT_ID)
    assert policy.mode == "enforce"
    with pytest.raises(GateRejected):
        await inspect_public_run_id(policy, run_id)

    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    root = f"/api/conversations/{conversation_id}/ag-ui"
    for turn in (run_id, str(uuid4())):
        frames = _run_frames(
            await client.post(
                f"{root}/runs",
                json=ag_ui_run_input(
                    conversation_id,
                    runId=turn,
                    messages=[{"id": turn, "role": "user", "content": "시작해 줘"}],
                ),
                headers={"Origin": "http://localhost:3000"},
            )
        )
        assert frames[0]["runId"] == turn
        assert frames[-1]["type"] == "RUN_FINISHED"
        replay = _run_frames(await client.get(f"{root}/runs/{turn}/stream"))
        assert replay[0]["runId"] == turn and replay[-1]["type"] == "RUN_FINISHED"
    snapshot = await client.get(f"{root}/snapshot")
    assert snapshot.status_code == 200, snapshot.text
    assert run_id in {link["runId"] for link in snapshot.json()["messageLinks"]}


@pytest.mark.parametrize("ending", ["", "-again"])
@pytest.mark.parametrize("kind", list(CONVERSATIONS))
async def test_a_protected_chat_still_checks_an_id_that_only_looks_like_a_first_request(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    kind: Builder,
    ending: str,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    chat = await db.get(Conversation, await seed_conversation_with_agent())
    assert chat is not None
    chat.source = "draft"
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    run_id = f"{kind}-initial:{CONVERSATIONS[kind]}{ending}"
    response = await client.post(
        f"/api/conversations/{chat.id}/ag-ui/runs",
        json=ag_ui_run_input(
            chat.id, runId=run_id, messages=[{"id": "first", "role": "user", "content": "안녕"}]
        ),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
