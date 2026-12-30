"""A company's own service model reaches the builder, skill builder and evaluation screens."""

import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from langchain_core.runnables import RunnableLambda
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.builder.sub_agents import helpers
from app.agent_runtime.model_client_cache import clear_model_cache
from app.config import settings
from app.exceptions import AppError
from app.llm_gateway.lifetime import model_lifetime
from app.models.system_llm_setting import SystemLlmSetting
from app.routers import skill_evaluations_support
from app.services import skill_builder_hidden_agent
from app.services.system_credential_resolver import SystemModelNotConfiguredError
from app.tenancy.checkpoint_audit import checkpoint_tenant
from tests.authz.d04_support import seed_scope
from tests.authz.e07_support import (
    credential,
    foreign_tenant,
    platform_llm,
    platform_model,
    set_limit,
)
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    await seed_scope(db)
    monkeypatch.setattr(helpers, "async_session", TestSession)


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    clear_model_cache()
    yield
    clear_model_cache()


async def _company_llm(
    db: AsyncSession, tenant: uuid.UUID, name: str, role: str = "text_primary"
) -> None:
    key = await credential(db, tenant_id=tenant, key=f"sk-{name}")
    db.add(SystemLlmSetting(tenant_id=tenant, role=role, credential_id=key.id, model_name=name))
    await db.commit()


@model_lifetime()
async def _builder_model(tenant: uuid.UUID, get: Any = helpers._get_builder_model) -> Any:
    """What a builder node gets inside a run of ``tenant``."""

    async def node(_: object) -> list[object]:
        return [await get()]

    config: Any = {"configurable": checkpoint_tenant(tenant)}
    return (await RunnableLambda(node).ainvoke({}, config))[0]


async def test_builder_uses_the_model_of_the_company_that_runs_it(db: AsyncSession) -> None:
    other = await foreign_tenant(db)
    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    await _company_llm(db, TEST_TENANT_ID, "company-model")
    await _company_llm(db, TEST_TENANT_ID, "company-fallback", "text_fallback")
    assert (await _builder_model(TEST_TENANT_ID)).model_name == "company-model"
    fallback = await _builder_model(TEST_TENANT_ID, helpers._get_fallback_model)
    assert fallback.model_name == "company-fallback"
    assert (await _builder_model(other)).model_name == "gpt-platform"
    assert await _builder_model(other, helpers._get_fallback_model) is None


async def test_builder_stops_when_the_company_may_not_use_platform_models(
    db: AsyncSession,
) -> None:
    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    await set_limit(db, allow_system_models=False)
    with pytest.raises(SystemModelNotConfiguredError):
        await _builder_model(TEST_TENANT_ID)


async def test_builder_uses_a_fresh_connection_after_a_key_is_saved(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _company_llm(db, TEST_TENANT_ID, "company-model")
    first = await _builder_model(TEST_TENANT_ID)
    assert await _builder_model(TEST_TENANT_ID) is not first
    clear_model_cache()
    assert await _builder_model(TEST_TENANT_ID) is not first


async def test_skill_builder_agent_starts_with_only_a_company_model(db: AsyncSession) -> None:
    await set_limit(db, allow_system_models=False)
    await _company_llm(db, TEST_TENANT_ID, "company-model")
    seed = AsyncMock(side_effect=RuntimeError("resolved"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(skill_builder_hidden_agent, "_seed_model_id", seed)
        with pytest.raises(RuntimeError, match="resolved"):
            await skill_builder_hidden_agent.get_or_create_skill_builder_agent(
                db, unit_context(TEST_USER_ID)
            )
    assert seed.await_args is not None and seed.await_args.args[1] == "company-model"


@pytest.mark.parametrize("configured", [True, False])
async def test_skill_builder_opens_with_the_company_setting(
    client: AsyncClient, db: AsyncSession, configured: bool
) -> None:
    """The company may not use platform models, so only its own setting lets a member start."""
    await platform_model(db)
    await set_limit(db, allow_system_models=False)
    if configured:
        await _company_llm(db, TEST_TENANT_ID, "company-model")
    else:
        await platform_llm(db, (await credential(db, tenant_id=None)).id)
    opened = await client.post(
        "/api/skill-builder", json={"mode": "create", "user_request": "회의록을 정리하는 스킬"}
    )
    if configured:
        assert opened.status_code == 201, opened.text
    else:
        assert opened.json()["error"]["code"] == "SYSTEM_LLM_NOT_CONFIGURED"


async def test_a_skill_evaluation_needs_the_company_setting(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    await set_limit(db, allow_system_models=False)
    monkeypatch.setattr(skill_evaluations_support, "record_evaluation_audit", AsyncMock())
    who = cast(Any, {"user": SimpleNamespace(id=TEST_USER_ID), "request": None})
    ids: dict[str, Any] = {"skill_id": uuid.uuid4(), "evaluation_set_id": uuid.uuid4()}
    with pytest.raises(AppError) as refused:
        await skill_evaluations_support.require_evaluation_system_llm(
            db, tenant_id=TEST_TENANT_ID, **who, **ids
        )
    assert refused.value.code == "SYSTEM_LLM_NOT_CONFIGURED"


async def test_auto_preparation_records_the_company_model_with_platform_off(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.agent_runtime.skill_builder import agent
    from app.services.skill_evaluation_set_preparation import (
        SkillEvaluationPreparationStatus,
        prepare_skill_evaluation_set,
    )
    from tests.test_skill_evaluation_set_preparation import _evaluation_set, _package_skill

    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    await set_limit(db, allow_system_models=False)
    await _company_llm(db, TEST_TENANT_ID, "company-smoke")
    skill = await _package_skill(db, tmp_path, eval_payload=None)
    monkeypatch.setattr("app.storage.paths.settings.data_root", str(tmp_path))

    def scripted(provider: str, model_name: str, **options: Any) -> FakeListChatModel:
        assert model_name == "company-smoke"
        return FakeListChatModel(
            responses=['{"evals":[{"input":"Summarize.","expected":"Summary."}]}']
        )

    def gateway_script(spec: Any, route: Any) -> FakeListChatModel:
        assert spec.purpose == "skill_eval"
        return scripted(route.provider, route.model_name)

    monkeypatch.setattr(agent, "role_model", gateway_script)
    result = await prepare_skill_evaluation_set(
        db=db,
        skill=skill,
        user_id=TEST_USER_ID,
        source_kind="package_import",
        allow_llm_generation=True,
    )
    assert result.status == SkillEvaluationPreparationStatus.CREATED, result.reason
    evaluation = await _evaluation_set(db, result.evaluation_set_id)
    assert evaluation is not None and evaluation.generation_strategy
    assert evaluation.generation_strategy["model_name"] == "company-smoke"
    example = evaluation.evals[0]
    assert isinstance(example, dict) and example["input"] == "Summarize."


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("worker_transport", ["direct", "agentgateway"])
async def test_paid_evaluation_keeps_the_quoted_model_instead_of_the_company_default(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    worker_transport: str,
) -> None:
    import json
    from decimal import Decimal

    import httpx2

    from app.models.skill_evaluation import SkillEvaluationRun
    from app.services.skill_evaluation_worker import SkillEvaluationWorker
    from app.skills.intake.evaluation import CRITERIA
    from tests.skill_intake.send_paths import LocalGateway, send_through
    from tests.skill_intake.test_evaluation import _install_for_evaluation

    primary = "company-primary"
    chosen = "company-quoted"
    sends: set[tuple[str, str, bool]] = set()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        body = json.loads(await request.aread())
        task = json.loads(body["messages"][-1]["content"])
        grading = "answer" in task
        stage = "grade" if grading else "answer"
        expected_key = request.headers["authorization"] == f"Bearer sk-{chosen}"
        sends.add((stage, body["model"], expected_key))
        grade = {"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1}
        message = {"role": "assistant", "content": json.dumps(grade) if grading else "3"}
        return httpx2.Response(
            200,
            json={
                "id": stage,
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
        )

    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    monkeypatch.setattr(
        httpx2.AsyncHTTPTransport, "handle_async_request", lambda _, request: respond(request)
    )
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await set_limit(db, allow_system_models=False)
    for role, model, rate in (
        ("text_primary", primary, Decimal("0.000001")),
        ("text_fallback", chosen, Decimal("0.000002")),
    ):
        await _company_llm(db, TEST_TENANT_ID, model, role)
        await platform_model(db, model, cost_per_input_token=rate, cost_per_output_token=rate * 2)

    path = f"/api/skills/{skill.id}/evaluations"
    created = await client.post(
        path, json={"name": "모델 선택 확인", "evals": [{"input": "1 + 2", "expected": "3"}]}
    )
    assert created.status_code == 201, created.text
    path += "/" + created.json()["id"]
    options: dict[str, Any] = {"version": 2, "trigger_enabled": False, "baseline_comparison": False}
    default = await client.post(path + "/estimate", json=options)
    assert default.status_code == 200, default.text
    assert default.json()["runner_model"] == primary

    options["grader_model_id"] = "text_fallback"
    estimate = await client.post(path + "/estimate", json=options)
    assert estimate.status_code == 200, estimate.text
    quote = estimate.json()
    assert quote["runner_model"] == chosen
    assert Decimal(quote["maximum_usd"]) == 2 * Decimal(default.json()["maximum_usd"])
    worker = SkillEvaluationWorker()
    monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", worker)
    submission = {
        **options,
        "quote_id": quote["quote_id"],
        "expires_at": quote["expires_at"],
        "budget_usd": quote["maximum_usd"],
        "paid_consent": True,
        "external_consent": True,
    }
    changed = await client.post(
        path + "/runs", json={**submission, "grader_model_id": "text_primary"}
    )
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "quote_changed"
    queued = await client.post(path + "/runs", json=submission)
    assert queued.status_code == 201, queued.text
    assert not sends
    if worker_transport == "agentgateway":
        send_through(monkeypatch, LocalGateway(monkeypatch, cast(Any, respond)).handler)
    run = await worker.run_once(db, uuid.UUID(queued.json()["id"]))
    await db.commit()
    assert run is not None and run.status == "completed", (run and run.error_message, sends)
    assert sends == {("answer", chosen, True), ("grade", chosen, True)}
    history = await client.get(path + "/runs")
    assert history.status_code == 200, history.text
    result = next(item for item in history.json() if item["id"] == queued.json()["id"])
    assert result["runner_model"] == quote["runner_model"]
    assert Decimal(result["usage"]["exact_cost_usd"]) == Decimal("0.000072")

    async with TestSession() as reread:
        stored = await reread.get_one(SkillEvaluationRun, run.id)
        plan = (stored.run_config or {}).get("quote")
        assert isinstance(plan, dict)
        assert plan["quote_id"] == quote["quote_id"] and plan["rates"] == quote["rate_version"]
        assert plan["provider"] == "openai" and not plan.get("gateway")
        assert plan["model"] == chosen and stored.runner_model == chosen
        assert stored.usage and Decimal(str(stored.usage["exact_cost_usd"])) == Decimal("0.000072")


@pytest.mark.parametrize("policy", ["company_only", "company_preferred", "inherited"])
async def test_builder_entry_points_agree_on_the_current_company_model(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    policy: str,
) -> None:
    from langgraph.checkpoint.memory import InMemorySaver
    from starlette.requests import Request

    from app.agent_runtime.assistant import assistant_agent
    from app.agent_runtime.skill_builder.agent import build_skill_builder_chat_model
    from app.services.conversation_agent_context import resolve_agent_context
    from tests.authz.g03_support import seed_conversation
    from tests.conftest import override_get_current_user

    monkeypatch.setattr("app.config.settings.data_root", str(tmp_path))
    monkeypatch.setattr(assistant_agent, "get_checkpointer", InMemorySaver)
    monkeypatch.setattr(assistant_agent, "compile_assistant", lambda _db, _a, _c, model, _s: model)
    context = unit_context(TEST_USER_ID)
    user = await override_get_current_user()
    conversation = await seed_conversation(db)
    assert conversation.agent_id is not None
    await _company_llm(db, await foreign_tenant(db), "other-model")
    platform = await platform_model(db, "gpt-platform")
    company = await platform_model(db, "company-model")
    if policy != "company_only":
        await platform_llm(db, (await credential(db, tenant_id=None)).id)
    else:
        await set_limit(db, allow_system_models=False)
    if policy != "inherited":
        await _company_llm(db, TEST_TENANT_ID, company.model_name)
    expected = platform if policy == "inherited" else company

    assert (await _builder_model(TEST_TENANT_ID)).model_name == expected.model_name
    async with model_lifetime():
        assistant = await assistant_agent.build_assistant_agent(
            db, conversation.agent_id, context, f"assistant_{conversation.agent_id}"
        )
        assert assistant.model_name == expected.model_name
        skill = await build_skill_builder_chat_model(db, tenant_id=TEST_TENANT_ID)
        assert skill.catalog is not None
        assert skill.catalog.tenant_credential is (policy != "inherited")
        assert skill.catalog.api_key is None
        assert skill.model_name == skill.catalog.model_name == cast(Any, skill.model).model_name
        assert skill.model_name == expected.model_name

    await skill_evaluations_support.require_evaluation_system_llm(
        db,
        tenant_id=TEST_TENANT_ID,
        user=user,
        request=Request({"type": "http", "method": "POST", "path": "/api/skills", "headers": []}),
        skill_id=uuid.uuid4(),
        evaluation_set_id=uuid.uuid4(),
    )
    opened = await client.post(
        "/api/skill-builder", json={"mode": "create", "user_request": "회의록을 정리해 줘"}
    )
    assert opened.status_code == 201, opened.text
    hidden, created = await skill_builder_hidden_agent.get_or_create_skill_builder_agent(
        db, context
    )
    assert not created and hidden.tenant_id == TEST_TENANT_ID and hidden.model_id == expected.id
    prepared = await resolve_agent_context(
        db, uuid.UUID(opened.json()["conversation_id"]), user, context=context
    )
    assert prepared.runtime_profile == "skill_builder"
    assert prepared.org_context.tenant_id == TEST_TENANT_ID
    assert prepared.model_name == expected.model_name


@pytest.mark.parametrize("change", ["platform_disabled", "model_removed"])
async def test_an_existing_builder_session_recovers_only_after_a_company_model_is_available(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.assistant import assistant_agent
    from app.agent_runtime.skill_builder.agent import build_skill_builder_chat_model
    from app.services.conversation_agent_context import resolve_agent_context
    from app.services.system_credential_resolver import get_setting
    from tests.authz.g03_support import seed_conversation
    from tests.conftest import override_get_current_user

    monkeypatch.setattr("app.config.settings.data_root", str(tmp_path))
    monkeypatch.setattr(assistant_agent, "get_checkpointer", InMemorySaver)
    context = unit_context(TEST_USER_ID)
    user = await override_get_current_user()
    parent = await seed_conversation(db)
    assert parent.agent_id is not None
    await platform_model(db, "gpt-platform")
    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    body = {"mode": "create", "user_request": "기존 회의록을 정리해 줘"}
    opened = await client.post("/api/skill-builder", json=body)
    assert opened.status_code == 201, opened.text
    conversation = uuid.UUID(opened.json()["conversation_id"])
    if change == "platform_disabled":
        await set_limit(db, allow_system_models=False)
    else:
        slot = await get_setting(db, "text_primary")
        assert slot is not None
        slot.credential_id = None
        await db.commit()
    with pytest.raises(SystemModelNotConfiguredError):
        await _builder_model(TEST_TENANT_ID)
    with pytest.raises(SystemModelNotConfiguredError):
        await assistant_agent.build_assistant_agent(
            db, parent.agent_id, context, f"assistant_{parent.agent_id}"
        )
    with pytest.raises(SystemModelNotConfiguredError):
        await build_skill_builder_chat_model(db, tenant_id=TEST_TENANT_ID)
    with pytest.raises(AppError) as refused:
        await resolve_agent_context(db, conversation, user, context=context)
    assert refused.value.code == "SYSTEM_LLM_NOT_CONFIGURED"
    blocked = await client.post("/api/skill-builder", json=body)
    assert blocked.json()["error"]["code"] == "SYSTEM_LLM_NOT_CONFIGURED"
    await _company_llm(db, TEST_TENANT_ID, "new-company-model")
    resumed = await resolve_agent_context(db, conversation, user, context=context)
    assert resumed.model_name == "new-company-model"
    assert (await _builder_model(TEST_TENANT_ID)).model_name == resumed.model_name
    assert (await client.post("/api/skill-builder", json=body)).status_code == 201
