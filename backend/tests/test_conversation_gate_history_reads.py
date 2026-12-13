"""The authenticated history endpoints reproject old turns and recheck before returning."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.policy import GatePolicy
from app.guardrails.detectors import Finding
from app.models.conversation_run import ConversationRun
from app.models.guardrail_template import GuardrailTemplate, GuardrailTemplateVersion
from app.models.organization import Tenant
from app.routers import conversation_transcript
from app.schemas.conversation import MessagesEnvelope
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import ag_ui_snapshot
from app.services.thread_branch_service import _CheckpointSlim
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_conversation_run_message_links import _create_run, _seed_conversation
from tests.test_thread_branch import _FakeCheckpointer

pytestmark = pytest.mark.asyncio


async def test_historical_checkpoint_reprojected_across_web_read_endpoints(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, conversation = await _seed_conversation(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    policy = ConversationGateConfig(web_mode="enforce")
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: policy.model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    await _sign_in(raw_client)
    stem = "history-gate-fixture"
    user = HumanMessage(
        id="historical-user-message",
        content=[{"type": "text", "text": f"To {stem}@"}, {"type": "text", "text": "example.net"}],
    )
    assistant = AIMessage(id="historical-assistant-message", content="ordinary reply")
    checkpoint_id = "1f1ee397-719c-6f70-8000-0519d9e352e2"
    saver = _FakeCheckpointer([_CheckpointSlim(checkpoint_id, None, [user, assistant])])
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    url = f"/api/conversations/{conversation.id}"
    for path in (
        "/messages",
        "/messages?view=export",
        "/ag-ui/snapshot?display=true",
        "/ag-ui/history-page",
    ):
        response = await raw_client.get(url + path)
        assert response.status_code == 200, response.text
        assert stem not in response.text and "example.net" not in response.text
        assert "ordinary reply" in response.text and "[이메일]" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert checkpoint_id in response.text
        if "/ag-ui/" in path:
            data = response.json()
            version = data.get("history", data)["outputPolicyVersion"]
            assert len(version) == 64


async def test_empty_snapshot_discards_response_if_policy_changes_during_assembly(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, conversation = await _seed_conversation(db)
    await db.commit()
    await _sign_in(raw_client)
    old = None
    stronger = GatePolicy(TEST_TENANT_ID, "enforce")
    resolve = AsyncMock(side_effect=[old, stronger])
    monkeypatch.setattr(ag_ui_snapshot, "conversation_output_policy", resolve)
    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: _FakeCheckpointer([])
    )
    response = await raw_client.get(f"/api/conversations/{conversation.id}/ag-ui/snapshot")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
    assert resolve.await_count == 2


@pytest.mark.parametrize("view", ["owner", "export"])
async def test_first_policy_publication_while_reading_legacy_history_requires_a_new_read(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    _, conversation = await _seed_conversation(db)
    await db.commit()
    await _sign_in(raw_client)
    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: _FakeCheckpointer([])
    )
    read = conversation_transcript.read_transcript

    async def publish_during_read(session: AsyncSession, **kwargs: Any) -> MessagesEnvelope:
        result = await read(session, **kwargs)
        await session.execute(
            update(Tenant)
            .where(Tenant.id == TEST_TENANT_ID)
            .values(
                settings={
                    SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
                    WEB_PUBLISHED_KEY: True,
                },
            )
        )
        return result

    monkeypatch.setattr(conversation_transcript, "read_transcript", publish_during_read)
    response = await raw_client.get(
        f"/api/conversations/{conversation.id}/messages", params={"view": view}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"


async def test_export_does_not_recover_an_unfinished_checkpoint_after_failure(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, conversation = await _seed_conversation(db)
    failed = await _create_run(db, conversation=conversation, agent=agent)
    failed.status, failed.is_active = "failed", False
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant
    tenant.settings = {
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    conversation.title = "Stored title opaque-credential-fixture"
    await db.commit()
    await _sign_in(raw_client)
    saver = _FakeCheckpointer(
        [
            _CheckpointSlim(
                "head",
                None,
                [
                    HumanMessage(id="question", content="please continue"),
                    AIMessage(id="partial", content="unsealed-address@"),
                ],
            )
        ]
    )
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr(
        conversation_transcript,
        "collect_conversation_secret_values",
        AsyncMock(return_value={"opaque-credential-fixture"}),
    )
    result = await raw_client.get(
        f"/api/conversations/{conversation.id}/messages", params={"view": "export"}
    )
    assert result.status_code == 200, result.text
    assert result.json()["latest_run"] is None
    assert "unsealed-address" not in result.text and "opaque-credential-fixture" not in result.text
    assert [row["content"] for row in result.json()["messages"]] == ["please continue"]


_PATHS = (
    "/messages",
    "/messages?view=export",
    "/ag-ui/snapshot?display=true",
    "/ag-ui/history-page",
)
_CLEAN_CHECKPOINT = "1f1ee397-719c-6f70-8000-0519d9e352e2"


async def _publish_gate(
    db: AsyncSession, *, guardrails: dict[str, Any] | None = None, kr_model: bool = False
) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant
    config = ConversationGateConfig(
        web_mode="enforce", required_detector="kr_model" if kr_model else "common"
    )
    tenant.settings = {
        SETTINGS_KEY: config.model_dump(),
        WEB_PUBLISHED_KEY: True,
        **({"guardrails": guardrails} if guardrails else {}),
    }
    await db.commit()


async def _company_template(db: AsyncSession, rule: dict[str, Any]) -> dict[str, Any]:
    template = GuardrailTemplate(
        id=uuid4(),
        tenant_id=TEST_TENANT_ID,
        name="Company rule",
        status="published",
        published_version=1,
        draft_rules=[rule],
    )
    db.add(template)
    await db.flush()
    db.add(
        GuardrailTemplateVersion(
            tenant_id=TEST_TENANT_ID, template_id=template.id, version=1, rules=[rule]
        )
    )
    await db.flush()
    return {"mode": "enforced", "default_template": f"company:{template.id}"}


def _history(monkeypatch: pytest.MonkeyPatch, checkpoint_id: str = _CLEAN_CHECKPOINT) -> None:
    saver = _FakeCheckpointer(
        [
            _CheckpointSlim(
                checkpoint_id,
                None,
                [
                    HumanMessage(id="question", content="hello"),
                    AIMessage(id="answer", content="ordinary reply"),
                ],
            )
        ]
    )
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)


@pytest.mark.parametrize(
    ("conversation_id", "company"),
    [
        pytest.param("71fb2734-0339-4196-80b0-150aa509c700", None, id="card-plain"),
        pytest.param(
            "71fb2734-0339-4196-80b0-150aa509c700", "builtin:common-basic", id="card-minimum"
        ),
        pytest.param(
            "15868031-f7c6-4950-838d-bab2890aca25", "builtin:kr-default", id="phone-kr-default"
        ),
        pytest.param("82e5f813-c579-409d-b322-edef0a98dd7c", "kr-rule", id="postal-custom"),
        pytest.param("fd5d5b66-c2c8-4eb3-a499-0093752ca40f", "kr-rule", id="business-reg-custom"),
    ],
)
async def test_history_loads_when_the_conversation_id_reads_as_personal_data(
    raw_client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    conversation_id: str,
    company: str | None,
) -> None:
    _, conversation = await _seed_conversation(db, conversation_id=UUID(conversation_id))
    guardrails: dict[str, Any] | None = None
    kr_model = company == "builtin:kr-default"
    if company == "kr-rule":
        rule = {"id": "kr-all", "stages": ["output"], "packs": ["kr"], "action": "redact"}
        guardrails = await _company_template(db, rule)
    elif company:
        guardrails = {"mode": "enforced", "default_template": company}
    if kr_model:

        async def no_model_findings(text: str, _: str) -> list[Finding]:
            return []

        monkeypatch.setattr(ingress, "required_findings", no_model_findings)
        monkeypatch.setattr(settings, "guardrail_pii_model_url", "http://127.0.0.1:8095")
    await _publish_gate(db, guardrails=guardrails, kr_model=kr_model)
    await _sign_in(raw_client)
    _history(monkeypatch)
    for path in _PATHS:
        response = await raw_client.get(f"/api/conversations/{conversation.id}{path}")
        assert response.status_code == 200, (path, response.text)
        assert conversation_id in response.text and "ordinary reply" in response.text


async def test_history_keeps_a_lineage_checkpoint_that_reads_as_a_card_number(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoint_id = "1f0cfae4-9177-6656-8000-222013fab97d"
    _, conversation = await _seed_conversation(
        db, conversation_id=UUID("cdefabcd-fabc-4abc-bcad-abcdefabedca")
    )
    await _publish_gate(db)
    await _sign_in(raw_client)
    _history(monkeypatch, checkpoint_id)
    for path in _PATHS:
        response = await raw_client.get(f"/api/conversations/{conversation.id}{path}")
        assert response.status_code == 200, (path, response.text)
        assert checkpoint_id in response.text and "ordinary reply" in response.text
    snapshot = await raw_client.get(
        f"/api/conversations/{conversation.id}/ag-ui/snapshot?display=true"
    )
    body = snapshot.json()
    assert body["checkpointId"] == checkpoint_id
    assert [link["checkpointId"] for link in body["messageLinks"]] == [checkpoint_id] * 2


async def test_run_without_a_receipt_is_listed_by_its_physical_id(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "82e5f813-c579-409d-b322-edef0a98dd7c"
    agent, conversation = await _seed_conversation(db)
    db.add(
        ConversationRun(
            id=UUID(run_id),
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            user_id=agent.user_id,
            agent_id=agent.id,
            conversation_id=conversation.id,
            source="chat",
            status="completed",
            is_active=False,
        )
    )
    await _publish_gate(db)
    await _sign_in(raw_client)
    _history(monkeypatch)
    response = await raw_client.get(
        f"/api/conversations/{conversation.id}/ag-ui/snapshot?display=true"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["runId"] == body["selectedPhysicalRunId"] == run_id
