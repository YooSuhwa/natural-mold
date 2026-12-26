from __future__ import annotations

from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import update

from app.credentials.creation import CredentialCreation
from app.models.connection_profile import ConnectionProfile
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import Tool
from tests.authz.unit_scope_fixture import create_test_credential
from tests.integration.chat_run_support import Chat, open_chat, tool_calls, web_server

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NAME = "send_letter"


async def _attach_profiles(chat: Chat) -> tuple[UUID, UUID]:
    ctx = chat.context
    scope = {"tenant_id": ctx.tenant_id, "org_id": ctx.org_id, "user_id": ctx.user_id}
    async with chat.sessions() as db:
        await db.execute(
            update(Tool)
            .where(Tool.id == chat.tools[NAME])
            .values(credential_mode="per_user", credential_definition_key="http_bearer")
        )
        profiles: list[UUID] = []
        for label in ("home", "studio"):
            account = await create_test_credential(
                db, CredentialCreation("http_bearer", label, {"token": f"fixture-{label}"}), ctx
            )
            account.allowed_hosts = ["127.0.0.1"]
            profile = ConnectionProfile(
                **scope,
                credential_id=account.id,
                label=label,
                definition_key=account.definition_key,
            )
            db.add(profile)
            await db.flush()
            db.add(
                Binding(
                    **scope,
                    resource_type="tool",
                    resource_id=chat.tools[NAME],
                    credential_id=account.id,
                    profile_id=profile.id,
                    is_default=not profiles,
                )
            )
            profiles.append(profile.id)
        await db.commit()
    return profiles[0], profiles[1]


@pytest.mark.parametrize("path", ["contract", "lease"])
async def test_resume_retains_original_profile(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    called: list[str] = []

    def receive(name: str) -> tuple[int, bytes]:
        called.append(name)
        return 200, b"{}"

    async with web_server(receive) as url, open_chat(monkeypatch) as chat:
        if path == "lease":
            await chat.use_leases()
        await chat.add_http(url, NAME)
        first, second = await _attach_profiles(chat)
        chat.script([tool_calls((NAME, {})), AIMessage("done")])
        run = await chat.start()
        assert run.status == "interrupted", (run.error_code, run.error_message)
        assert (chat.leases > 0) == (path == "lease")
        assert await chat.asked() == [NAME]
        assert not called
        pinned = {f"tool:{chat.tools[NAME]}": str(first)}
        assert (run.metadata_json or {}).get("execution_connection_profiles") == pinned
        async with chat.sessions() as db:
            for profile, default in ((first, False), (second, True)):
                await db.execute(
                    update(Binding)
                    .where(Binding.profile_id == profile, Binding.resource_id == chat.tools[NAME])
                    .values(is_default=default)
                )
            await db.commit()
        chat.script([AIMessage("done")])
        resumed = await chat.answer({"type": "approve"})
        assert (resumed.status, resumed.error_code) == ("completed", None)
        assert (resumed.metadata_json or {}).get("execution_connection_profiles") == pinned
        assert called == [NAME]
