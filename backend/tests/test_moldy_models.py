from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from tests.authz.d04_support import allow
from tests.authz.d04_support import authz as authz
from tests.conftest import make_model
from tests.test_ag_ui_command_http import _body, _endpoint, _remote_predecessor
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured


def main_for(view):
    return {
        key: view[key]
        for key in ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
    }


def change(view, model):
    return {
        **request(),
        "intent": "select_model",
        "model_id": str(model),
        "expected_selection": view["model_selection"],
        "expected_generation": view["main_generation"],
        "previous": {"main": main_for(view), "conversation_id": view["execution_conversation_id"]},
    }


async def totals(db):
    return [
        await db.scalar(select(func.count()).select_from(table))
        for table in (
            ConversationRun,
            ConversationRunInput,
            AgUiCommandReceipt,
            TokenUsage,
            SpendEvent,
        )
    ]


async def test_revoked_selection_cannot_queue_charge_or_fall_back(
    db, client, configured, detached_reader
):
    alternate = await make_model(db, model_name="gpt-4o-mini", display_name="Other")
    await db.commit()
    first = (await client.post(SESSIONS, json={**request(), "model_id": str(configured)})).json()
    cid = UUID(first["conversation_id"])
    await _remote_predecessor(db, cid)
    before = await totals(db)
    current = await db.get_one(Model, configured)
    current.is_visible = False
    await db.commit()
    message = _body(cid)
    message["forwardedProps"] = {"moldy": {"main": main_for(first)}}
    response = await client.post(_endpoint(cid), json=message)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "MOLDY_MODEL_REQUIRED"
    assert not detached_reader and await totals(db) == before
    home = (await client.get(HOME)).json()
    assert home["status"] == "setup_required" and home["models"] == []
    assert [row["id"] for row in home["model_options"]] == [str(alternate.id)]
    agent = await db.get_one(Agent, UUID(home["agent_id"]), populate_existing=True)
    assert agent.model_id == configured and not agent.model_fallback_list
    assert (await client.post(SESSIONS, json=change(home, alternate.id))).status_code == 409
    assert await totals(db) == before


async def test_explicit_model_selection_is_scoped_and_requires_current_choice(
    db, client, configured
):
    new = await make_model(
        db,
        model_name="gpt-4o-mini",
        display_name="Allowed",
        supports_reasoning=True,
        context_window=128000,
    )
    hidden = await make_model(db, model_name="hidden", display_name="Hidden", is_visible=False)
    await make_model(db, model_name="speech", input_modalities=["audio"])
    await db.commit()
    choices = (await client.get(HOME)).json()["models"]
    assert [item["id"] for item in choices] == [str(configured), str(new.id)]
    assert all("reasoning" not in item for item in choices)
    assert choices[1] == {"id": str(new.id), "display_name": "Allowed", "context_window": 128000}
    assert "context_window" not in choices[0]
    for effort in ("high", "unknown", True, 1):
        assert (
            await client.post(
                SESSIONS, json={**request(), "model_id": str(new.id), "reasoning": effort}
            )
        ).status_code == 422
    session = (await client.post(SESSIONS, json=request())).json()
    home = (await client.get(HOME)).json()
    assert [row["id"] for row in home["models"]] == [str(configured)]
    assert (await client.post(SESSIONS, json=change(home, hidden.id))).status_code == 404
    body = change(home, new.id)
    assert (await client.post(SESSIONS, json={**body, "expected_generation": 5})).status_code == 409
    assert (
        await client.post(SESSIONS, json={**body, "mode": "separate", "expected_generation": None})
    ).status_code == 422
    for _ in range(2):
        result = await client.post(SESSIONS, json=body)
        assert result.status_code == 200, result.text
        assert result.json()["conversation_id"] == session["conversation_id"]
    assert (
        await client.post(SESSIONS, json={**body, "model_id": str(configured)})
    ).status_code == 409
    assert (await client.post(SESSIONS, json=change(home, configured))).status_code == 409
    now = (await client.get(HOME)).json()
    assert now["models"] == [choices[1]] and now["model_selection"] != home["model_selection"]
    assert (await client.post(SESSIONS, json=change(now, configured))).status_code == 200
    assert (await client.post(SESSIONS, json=body)).status_code == 409
    assert await totals(db) == [0] * 5


async def test_org_can_use_filters_choices_and_rechecks_after_revocation(
    db, client, configured, authz
):
    alternate = await make_model(db, model_name="gpt-4o-mini", display_name="Allowed")
    await db.commit()
    authz.use(allow(("can_use", f"llm_model:{configured}")))
    assert [m["id"] for m in (await client.get(HOME)).json()["models"]] == [str(configured)]
    assert (
        await client.post(SESSIONS, json={**request(), "model_id": str(alternate.id)})
    ).status_code == 404
    authz.use(mode="legacy")
    session = (await client.post(SESSIONS, json=request())).json()
    authz.use(
        allow(("can_run", "agent:" + session["agent_id"]), ("can_use", f"llm_model:{alternate.id}"))
    )
    result = await client.get(HOME)
    assert result.status_code == 200, result.text
    home = result.json()
    assert home["status"] == "setup_required" and home["models"] == []
    assert [row["id"] for row in home["model_options"]] == [str(alternate.id)]
    assert (await client.post(SESSIONS, json=change(home, configured))).status_code == 404
    assert (await client.post(SESSIONS, json=change(home, alternate.id))).status_code == 200
    assert await totals(db) == [0] * 5


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("change", ["visibility", "can_use", "fallback", "different"])
async def test_plain_main_rechecks_model_before_every_provider_call(
    db, configured, monkeypatch, change
):
    from unittest.mock import AsyncMock

    from langchain_core.messages import HumanMessage

    from app.agent_runtime.moldy_budget import MainHistory
    from app.authz import runtime
    from app.authz.org_context import OrgContext
    from app.authz.service import AuthzService
    from app.chat_recovery.fence import ExecutionPermissionChanged, claim_run_owner, run_fence_scope
    from app.services.conversation_run_state import transition_run
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.authz.d04_support import FakeAuthz
    from tests.test_moldy_admission import seed_main

    main, _ = await seed_main(db)
    cid = main.execution_conversation_id
    ctx = OrgContext(main.org_id, main.tenant_id, main.user_id)
    prior = (await db.scalars(select(ConversationRun).filter_by(conversation_id=cid))).one()
    await transition_run(db, prior, "completed")
    await db.commit()
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution

    assert prior.agent_id
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=prior.agent_id,
            context=ctx,
            source="chat",
            input_preview="hello",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    worker = "moldy-eg-e-no-tools"
    await transition_run(db, run, "running", worker_instance_id=worker)
    from app.agent_runtime.runtime_config import AgentConfig

    original_model = await db.scalar(select(Agent.model_id).where(Agent.id == prior.agent_id))
    cfg = AgentConfig(
        provider="openai",
        model_name="gpt-4o-mini",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=str(cid),
        org_context=ctx,
        agent_id=str(prior.agent_id),
        user_id=str(ctx.user_id),
        model_id=str(original_model),
    )
    fence = claim_run_owner(run, worker).with_config(cfg)
    assert fence.main_model_id == str(original_model)
    assert fence.return_sources is not None and not fence.selection_input_id
    await db.commit()
    handler = AsyncMock()
    msg = prompt([HumanMessage(content="hello", id="main")])
    with run_fence_scope(fence):
        await MainHistory().awrap_model_call(msg, handler)
        handler.assert_awaited_once()
        before = await totals(db)
        agent = await db.get_one(Agent, prior.agent_id)
        model = await db.get_one(Model, agent.model_id)
        assert configured != model.id
        if change == "can_use":
            monkeypatch.setattr(
                runtime,
                "_current",
                AuthzService(
                    FakeAuthz(allow(("can_use", f"llm_model:{configured}"))),
                    mode="enforce",
                    enforce_types=frozenset({"llm_model"}),
                ),
            )
        elif change == "different":
            agent.model_id = configured
        elif change == "visibility":
            model.is_visible = False
        else:
            agent.model_fallback_list = [str(configured)]
        await db.commit()
        with pytest.raises(ExecutionPermissionChanged):
            await MainHistory().awrap_model_call(msg, handler)
        handler.assert_awaited_once()
        assert await totals(db) == before


async def test_registered_output_caps_the_actual_main_request_not_the_shared_client(
    db, monkeypatch
):
    from dataclasses import replace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_core.runnables import RunnableBinding
    from pydantic import SecretStr

    from app.agent_runtime.gateway_cost import GatewayChatOpenAI
    from app.agent_runtime.moldy_budget import MainInputLimitExceeded, cap, prepare, recheck
    from app.agent_runtime.runtime_config import OrganizationChatConfig
    from app.authz.org_context import OrgContext
    from app.chat_recovery import fence
    from app.services.conversation_agent_context import resolve_agent_context
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.conftest import override_get_current_user
    from tests.test_moldy_admission import seed_main

    ctx, _ = await seed_main(db)
    cid = ctx.execution_conversation_id
    owner = OrgContext(ctx.org_id, ctx.tenant_id, ctx.user_id)
    record = (
        await db.scalars(
            select(Model).join(Agent, Agent.model_id == Model.id).where(Agent.is_moldy_managed)
        )
    ).one()
    record.provider = "openai_compatible"
    record.model_name = "test-local"
    record.context_window = 32768
    record.max_output_tokens = 1024
    await db.commit()
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only"),
    )
    cfg = await resolve_agent_context(db, cid, await override_get_current_user(), context=owner)
    assert isinstance(cfg, OrganizationChatConfig)
    lease = fence.RunFence(
        uuid4(), "worker", 1, uuid4(), owner, cid, contract_version=1, return_sources=()
    )
    monkeypatch.setattr(fence, "visible_main_messages", AsyncMock(return_value=frozenset({"q"})))
    model = GatewayChatOpenAI(
        model="test-local", api_key=SecretStr("test-only"), profile={"max_input_tokens": 32768}
    )
    tools = [
        {"type": "function", "function": {"name": f"tool{i}", "description": "x" * 1080}}
        for i in range(26)
    ]
    req = prompt([HumanMessage(content="안녕", id="q")]).override(
        model=model, tools=[*tools], system_message=SystemMessage(content="s" * 15827)
    )
    with pytest.raises(MainInputLimitExceeded):
        recheck(req)

    async def check(config, request, expected, active=lease):
        with fence.run_fence_scope(active.with_config(config)):
            prepared = await prepare(request)
            recheck(prepared)
            assert cap(prepared) == 31129 - expected
            assert isinstance(prepared.model, GatewayChatOpenAI)
            bound = prepared.model.bind_tools(prepared.tools, **prepared.model_settings)
            assert isinstance(bound, RunnableBinding)
            payload = prepared.model._get_request_payload(prepared.messages, **bound.kwargs)
            assert payload["max_completion_tokens"] == expected
            assert "max_tokens" not in payload and len(payload["tools"]) == 26

    await check(cfg, req, 1024)
    await check(cfg, req.override(model_settings={"max_tokens": 4096}), 1024)
    await check(
        replace(cfg, main_output_limit=32768),
        req.override(tools=req.tools, system_message=None),
        6553,
    )
    with fence.run_fence_scope(lease.with_config(replace(cfg, main_output_limit=None))):
        small = await prepare(req.override(tools=[], system_message=None))
        assert cap(small) == 24576 and not small.model_settings
    with fence.run_fence_scope(lease.with_config(cfg)), pytest.raises(MainInputLimitExceeded):
        await prepare(
            req.override(model=model.model_copy(update={"disabled_params": {"max_tokens": None}}))
        )
    await check(cfg, req.override(model_settings={"max_completion_tokens": 512}), 512)
    await check(cfg, req.override(model=model.model_copy(update={"max_tokens": 256})), 256)
    await check(
        cfg,
        req.override(
            model=model.model_copy(
                update={"profile": {"max_input_tokens": 32768, "max_output_tokens": 768}}
            )
        ),
        768,
    )
    record.max_output_tokens = 2048
    await db.commit()
    changed = await resolve_agent_context(db, cid, await override_get_current_user(), context=owner)
    await check(changed, req, 2048)
    for other in (
        replace(cfg, provider="anthropic"),
        replace(cfg, model_name="other"),
        replace(cfg, model_fallback_chain=[{"provider": "openai"}]),
    ):
        with pytest.raises(MainInputLimitExceeded):
            await check(other, req, 1024)
    with pytest.raises(MainInputLimitExceeded):
        await check(cfg, req, 1024, replace(lease, return_sources=None))
    assert model.max_tokens is None and not req.model_settings


@pytest.mark.parametrize("stage", ["running", "approval", "input"])
async def test_model_is_locked_until_the_last_execution_or_wait_clears(
    db, client, configured, stage
):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from app.models.approval_request import ApprovalRequest
    from app.services.conversation_run_state import transition_run

    alternate = await make_model(db, model_name="gpt-4o-mini", display_name="Other")
    await db.commit()
    first = (await client.post(SESSIONS, json={**request(), "model_id": str(configured)})).json()
    original = (await client.get(HOME)).json()
    assert not original["access"].get("model_busy")
    run = await _remote_predecessor(db, UUID(first["conversation_id"]))
    wait = None
    if stage != "running":
        await transition_run(db, run, "completed")
        if stage == "approval":
            wait = ApprovalRequest(
                tenant_id=run.tenant_id,
                org_id=run.org_id,
                run_id=run.id,
                conversation_id=run.conversation_id,
                source="chat",
                interrupt_id="check-model-approval",
                subject_user_id=run.user_id,
                decider_user_id=run.user_id,
                args_digest="a" * 64,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        else:
            wait = ConversationRunInput(
                conversation_id=run.conversation_id,
                agent_id=run.agent_id,
                user_id=run.user_id,
                source="chat",
                client_request_id=str(uuid4()),
                status="pending",
                position=1,
                input_payload={"messages": [{"role": "user", "content": "아직 대기 중"}]},
                attachment_ids=[],
            )
        db.add(wait)
        await db.commit()
    home = (await client.get(HOME)).json()
    assert home["access"]["model_busy"] is True
    assert home["access"]["revision"] == original["access"]["revision"]
    counts = await totals(db)
    result = await client.post(SESSIONS, json=change(original, alternate.id))
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == "MOLDY_MODEL_BUSY"
    assert await totals(db) == counts
    if wait is not None:
        wait.status = "canceled"
    else:
        await transition_run(db, run, "completed")
    await db.commit()
    ready = (await client.get(HOME)).json()
    assert not ready["access"].get("model_busy")
    assert ready["models"] == original["models"]
    assert ready["model_selection"] == original["model_selection"]
    assert (await client.post(SESSIONS, json=change(ready, alternate.id))).status_code == 200
    assert (await client.get(HOME)).json()["models"][0]["id"] == str(alternate.id)
