"""Saving a company connection must spare the current answer and affect the next turn."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from uuid import UUID

import httpx
import httpx2
import pytest
from fastapi import FastAPI
from langchain_core.runnables import RunnableConfig, RunnableLambda
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import lease_owned_model_client as owned
from app.agent_runtime.builder.sub_agents import helpers
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.llm_gateway.lifetime import model_lifetime
from app.llm_gateway.system_chat import graph_model
from app.models.execution_contract import Attempt
from app.services.chat.chat_execution_preparation import prepare_executable_conversation
from app.services.conversation_agent_context import resolve_agent_context
from app.services.system_credential_resolver import SystemModelNotConfiguredError
from app.tenancy.checkpoint_audit import checkpoint_tenant
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.e07_support import TENANT, credential, platform_llm, set_limit
from tests.authz.e09_support import MEMBER, acting_as, make_admin
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TestSession
from tests.llm_gateway.fakes import ANSWERS, MODELS, URLS, frame

ADMIN = CurrentUser(id=OTHER_USER_ID, email="other@test.com", name="관리자", is_super_user=False)
CONNECTIONS = f"{TENANT}/credentials"
ROLES = f"{TENANT}/llm-settings"
BEFORE = {"api_key": "fixture-before", "base_url": URLS["openai"]}
AFTER = {"api_key": "fixture-after", "base_url": URLS["openai"]}


class CompanyModel(httpx2.AsyncBaseTransport):
    def __init__(self, save: Callable[[], Awaitable[None]]) -> None:
        self.save = save
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        replies = {
            f"Bearer {BEFORE['api_key']}": "기존 연결",
            f"Bearer {AFTER['api_key']}": "새 연결",
        }
        reply = replies.get(request.headers.get("authorization", ""))
        if (
            reply is None
            or request.url.host != "openai.example.test"
            or body["model"] != MODELS["openai"]
        ):
            return httpx2.Response(403, json={"error": {"message": "회사 연결이 아닙니다."}})

        async def data() -> AsyncIterator[bytes]:
            if body.get("stream"):
                yield f"data: {json.dumps(frame(reply))}\n\n".encode()
                tail = f"data: {json.dumps(frame(' 답변'))}\n\ndata: [DONE]\n\n".encode()
            else:
                encoded = json.dumps(
                    ANSWERS["openai"](reply + " 답변"), ensure_ascii=False
                ).encode()
                split = encoded.index(" 답변".encode())
                yield encoded[:split]
                tail = encoded[split:]
            await self.save()
            if self.closed:
                raise httpx2.ReadError("답변 도중 연결이 닫혔습니다.", request=request)
            yield tail

        kind = "text/event-stream" if body.get("stream") else "application/json"
        return httpx2.Response(200, headers={"content-type": kind}, content=data())


async def _turn(purpose: str, conversation: UUID | None) -> str | None:
    if purpose == "builder":

        async def draft(text: str) -> str | None:
            return await helpers.invoke_for_text("지침을 만드세요.", text, min_length=1)

        config: RunnableConfig = {
            "configurable": {
                **checkpoint_tenant(TEST_TENANT_ID),
                "moldy_org_id": str(TEST_ORG_ID),
                "moldy_user_id": str(MEMBER.id),
            }
        }
        return await RunnableLambda(draft).ainvoke("회의록을 정리해 줘", config)

    assert conversation is not None
    async with TestSession() as db:
        context = unit_context(MEMBER.id)
        await prepare_executable_conversation(db, conversation, context)
        cfg = await resolve_agent_context(db, conversation, MEMBER, context=context)
        await db.commit()
    async with model_lifetime():
        model = graph_model(cfg, purpose, run_id=None)
        assert model is not None
        return "".join([piece.text async for piece in model.astream("회의록을 정리해 줘")])


async def _connection(
    client: httpx.AsyncClient, name: str, data: dict[str, str]
) -> tuple[str, str]:
    created = await client.post(
        CONNECTIONS,
        json={
            "name": name,
            "definition_key": "openai_compatible",
            "data": data,
            "allowed_org_ids": [str(TEST_ORG_ID)],
        },
    )
    assert created.status_code == 201
    assert data["api_key"] not in created.text
    row = created.json()
    return row["id"], row["updated_at"]


@pytest.mark.parametrize(
    ("purpose", "fallback"),
    [
        pytest.param("builder", False, id="builder"),
        pytest.param("builder", True, id="builder-fallback"),
        pytest.param("skill_builder", False, id="skill_builder"),
        pytest.param("assistant", False, id="assistant"),
    ],
)
async def test_builder_finishes_on_the_old_key_and_uses_the_saved_key_next_turn(
    db: AsyncSession,
    client: httpx.AsyncClient,
    test_app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    purpose: str,
    fallback: bool,
) -> None:
    monkeypatch.setattr("app.config.settings.data_root", str(tmp_path))
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(helpers, "async_session", TestSession)
    await seed_scope(db)
    await make_admin(db, OTHER_USER_ID)
    parent = await seed_conversation(db)
    await platform_llm(db, (await credential(db, tenant_id=None)).id)
    await set_limit(db, allow_system_models=False)
    with acting_as(test_app, ADMIN, TEST_ORG_ID):
        key, updated = await _connection(client, "회사 모델", BEFORE)
        headers = {"If-Match": f'"{updated}"'}
        path = f"{CONNECTIONS}/{key}"
        primary = {"role": "text_primary", "credential_id": key, "model_name": MODELS["openai"]}
        if fallback:
            rejected, _ = await _connection(
                client, "기본 모델의 거절된 연결", {**BEFORE, "api_key": "fixture-rejected"}
            )
            backup = {**primary, "role": "text_fallback"}
            assert (await client.put(ROLES, json=backup)).status_code == 200
            primary["credential_id"] = rejected
        assert (await client.put(ROLES, json=primary)).status_code == 200

    saved = False

    async def rotate() -> None:
        nonlocal saved
        if saved:
            return
        with acting_as(test_app, ADMIN, TEST_ORG_ID):
            result = await client.patch(path, headers=headers, json={"data": AFTER})
        assert result.status_code == 200
        assert result.json()["id"] == key
        assert AFTER["api_key"] not in result.text
        saved = True

    monkeypatch.setattr(owned, "_new_async_transport", lambda _: CompanyModel(rotate))
    conversation = None
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        refused = await client.patch(path, headers=headers, json={"data": AFTER})
        assert refused.status_code == 403
        if purpose == "skill_builder":
            opened = await client.post(
                "/api/skill-builder",
                json={"mode": "create", "user_request": "회의록을 정리하는 스킬"},
            )
            assert opened.status_code == 201
            conversation = UUID(opened.json()["conversation_id"])
        elif purpose == "assistant":
            opened = await client.put(
                f"/api/agents/{parent.agent_id}/assistant/conversation/settings"
            )
            assert opened.status_code == 200
            conversation = UUID(opened.json()["conversation_id"])

    assert await _turn(purpose, conversation) == "기존 연결 답변"
    assert saved
    assert await _turn(purpose, conversation) == "새 연결 답변"
    async with TestSession() as check:
        sent = select(Attempt).where(
            Attempt.purpose == purpose,
            Attempt.tenant_id == TEST_TENANT_ID,
            Attempt.org_id == TEST_ORG_ID,
            Attempt.outcome == "success",
        )
        assert await check.scalar(sent) is not None

    with acting_as(test_app, ADMIN, TEST_ORG_ID):
        assert (await client.put(ROLES, json={"role": "text_primary"})).status_code == 200
    if purpose == "builder":
        with pytest.raises(SystemModelNotConfiguredError):
            await _turn(purpose, conversation)
    else:
        with pytest.raises(AppError) as blocked:
            await _turn(purpose, conversation)
        assert blocked.value.code == "SYSTEM_LLM_NOT_CONFIGURED"
    with acting_as(test_app, ADMIN, TEST_ORG_ID):
        assert (await client.put(ROLES, json=primary)).status_code == 200
    assert await _turn(purpose, conversation) == "새 연결 답변"
