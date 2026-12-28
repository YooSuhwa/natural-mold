"""A Gmail send endpoint that accepts one access token (3-5 built-in OAuth tool tests)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime import tool_factory
from app.credentials import tenant_encryption
from app.models.credential import Credential
from app.models.tool import AgentToolLink, Tool
from tests.authz.e01_support import add_credential

DEFINITION = "google_workspace_oauth2"
MAIL = {"to": "team@example.com", "subject": "Weekly update", "body": "Hello team"}


def gmail_values(token: str, *, expires_in: float = 3600) -> dict[str, Any]:
    return {
        "access_token": token,
        "refresh_token": "refresh-1",
        "client_id": "client-1",
        "client_secret": "client-secret-1",
        "expires_at": time.time() + expires_in,
    }


async def gmail_credential(
    db: AsyncSession, owner: UUID, token: str, *, expires_in: float = 3600
) -> Credential:
    credential = await add_credential(db, owner=owner, definition_key=DEFINITION)
    await tenant_encryption.seal(credential, gmail_values(token, expires_in=expires_in), db=db)
    await db.commit()
    return credential


async def bind_gmail(db: AsyncSession, tool_id: UUID, agent_id: UUID, credential_id: UUID) -> None:
    if await db.get(Tool, tool_id) is not None:
        return
    credential = await db.get_one(Credential, credential_id)
    db.add(
        Tool(
            id=tool_id,
            user_id=credential.user_id,
            org_id=credential.org_id,
            tenant_id=credential.tenant_id,
            definition_key="gmail_send",
            name="gmail_send",
            parameters=dict(MAIL),
            credential_mode="shared",
            credential_id=credential_id,
            credential_definition_key=DEFINITION,
        )
    )
    await db.flush()
    db.add(AgentToolLink(agent_id=agent_id, tool_id=tool_id))
    await db.commit()


async def old_release_reconnect(
    sessions: async_sessionmaker[AsyncSession], credential_id: UUID, token: str
) -> None:
    """A reconnect written the way the previous release writes it (its model has no
    ``connection_kept_at``): new sealed values, ``active`` and a new ``updated_at``, leaving
    that column as it was."""
    async with sessions() as db:
        row = await db.get_one(Credential, credential_id)
        with db.no_autoflush:
            await tenant_encryption.seal(row, gmail_values(token), db=db)
            sealed = {
                "data_encrypted": row.data_encrypted,
                "key_id": row.key_id,
                "field_keys": row.field_keys,
            }
        db.expunge(row)
        columns = Credential.__table__.c
        await db.execute(
            text(
                "UPDATE credentials SET data_encrypted = :data_encrypted, key_id = :key_id, "
                "field_keys = :field_keys, status = 'active', updated_at = :updated_at "
                "WHERE id = :id"
            ).bindparams(
                bindparam("field_keys", type_=columns.field_keys.type),
                bindparam("updated_at", type_=columns.updated_at.type),
                bindparam("id", type_=columns.id.type),
            ),
            {**sealed, "updated_at": datetime.now(UTC).replace(tzinfo=None), "id": credential_id},
        )
        await db.commit()


@dataclass
class MockGmail:
    """Answers 200 for ``accepted`` and ``refusal`` for any other token; ``tokens`` lists the
    token of every request it received."""

    accepted: str
    refusal: int = 401
    tokens: list[str] = field(default_factory=list)
    before_reply: Callable[[], Awaitable[None]] | None = None

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.tokens.append(token)
        if self.before_reply:
            await self.before_reply()
        if token != self.accepted:
            return httpx.Response(self.refusal, json={"error": {"code": self.refusal}})
        return httpx.Response(200, json={"id": f"message-{len(self.tokens)}", "threadId": "t-1"})

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._answer))
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: client)
