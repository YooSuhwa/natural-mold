"""Register a personal Room news connection and repair it at its native interrupt."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from uuid import UUID

from app.authz.client import CheckQuery, open_client
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.room_work import RoomAssignment
from app.models.room_work_wait import RoomQuestionWait
from room_http import checked, give
from sqlalchemy import select
from work_fixtures import _script_prompt

if TYPE_CHECKING:
    import httpx
    from work_fixtures import WorkFixture


_NEWS = "naver_search_news"
_CREDENTIAL = "naver_search"


@asynccontextmanager
async def _allow_creation(manager: httpx.AsyncClient, fx: WorkFixture) -> AsyncIterator[None]:
    path = f"/api/orgs/{fx.org_id}/capabilities"
    principal = {"type": "user", "id": str(fx.requester_id)}
    query = {"principal_type": "user", "principal_id": str(fx.requester_id)}
    current = await checked(manager, "GET", path, 200, params=query)
    original = {row["capability"] for row in current.json()["items"]}
    required = {"cap_create_tool", "cap_create_agent"} - original
    if not required:
        yield
        return
    await checked(
        manager,
        "PUT",
        path,
        200,
        headers={"If-Match": current.headers["etag"]},
        json={"principal": principal, "capabilities": sorted(original | required)},
    )
    try:
        yield
    finally:
        latest = await checked(manager, "GET", path, 200, params=query)
        grants = {row["capability"] for row in latest.json()["items"]}
        await checked(
            manager,
            "PUT",
            path,
            200,
            headers={"If-Match": latest.headers["etag"]},
            json={"principal": principal, "capabilities": sorted(grants - required)},
        )


async def _register_news(requester: httpx.AsyncClient, fx: WorkFixture) -> UUID:
    definition = (await checked(requester, "GET", f"/api/tool-types/{_NEWS}", 200)).json()
    if definition["key"] != _NEWS or definition["credential_definition_keys"] != [_CREDENTIAL]:
        raise AssertionError("Expected the registered Naver News tool type")
    tool = (
        await checked(
            requester,
            "POST",
            "/api/tools",
            201,
            json={"definition_key": _NEWS, "name": _NEWS, "parameters": {}},
        )
    ).json()
    if tool["user_id"] != str(fx.requester_id) or tool["registration_state"] != "approved":
        raise AssertionError("Expected an approved personal news tool")
    tool_id = UUID(tool["id"])
    mode = (
        await checked(
            requester,
            "PUT",
            f"/api/tools/{tool_id}/credential-mode",
            200,
            json={"credential_mode": "per_user", "credential_definition_key": _CREDENTIAL},
        )
    ).json()
    if mode["credential_mode"] != "per_user" or mode["binding_count"] != 0:
        raise AssertionError("The news tool must start without a caller binding")
    return tool_id


async def _expired_binding(requester: httpx.AsyncClient, fx: WorkFixture, tool: UUID) -> UUID:
    from timeline_connection_endpoint import FIXTURE_CLIENT_ID, FIXTURE_CLIENT_SECRET

    credential = (
        await checked(
            requester,
            "POST",
            "/api/credentials",
            201,
            json={
                "definition_key": _CREDENTIAL,
                "name": "로컬 뉴스 연결",
                "data": {"client_id": FIXTURE_CLIENT_ID, "client_secret": FIXTURE_CLIENT_SECRET},
            },
        )
    ).json()
    if (
        credential["user_id"] != str(fx.requester_id)
        or credential["is_system"]
        or credential["is_shared"]
        or credential["status"] != "active"
        or set(credential["field_keys"]) != {"client_id", "client_secret"}
    ):
        raise AssertionError("The active credential must belong to the requester alone")
    credential_id = UUID(credential["id"])
    binding = (
        await checked(
            requester,
            "PUT",
            f"/api/credential-bindings/tool/{tool}",
            200,
            json={"credential_id": str(credential_id)},
        )
    ).json()
    if (binding["resource_id"], binding["credential_id"]) != (str(tool), str(credential_id)):
        raise AssertionError("The caller's binding must target the selected tool and credential")
    expired = (
        await checked(
            requester,
            "PATCH",
            f"/api/credentials/{credential_id}",
            200,
            headers={"If-Match": '"' + credential["updated_at"] + '"'},
            json={"status": "expired"},
        )
    ).json()
    if expired["status"] != "expired" or expired["last_tested_at"] is not None:
        raise AssertionError("Expected an expired local credential that was never sent for testing")
    return credential_id


async def create_connection_agent(fx: WorkFixture) -> UUID:
    middleware = [
        {
            "type": "human_in_the_loop",
            "params": {"interrupt_on": {_NEWS: {"allowed_decisions": ["approve", "reject"]}}},
        }
    ]
    async with fx.client("manager") as manager, fx.client("requester") as requester:
        async with _allow_creation(manager, fx):
            tool = await _register_news(requester, fx)
            saved = (
                await checked(
                    requester,
                    "POST",
                    "/api/agents",
                    201,
                    json={
                        "name": "연결 후 뉴스 검색",
                        "system_prompt": _script_prompt("E2E_ROOM_CONNECTION_WAIT"),
                        "model_id": str(fx.identities.model_id),
                        "identity_mode": "per_user",
                        "tool_ids": [str(tool)],
                        "middleware_configs": middleware,
                    },
                )
            ).json()
            if (
                [item["id"] for item in saved["tools"]] != [str(tool)]
                or saved["identity_mode"] != "per_user"
                or saved["middleware_configs"] != middleware
            ):
                raise AssertionError(
                    "The Room agent must require approval for its personal news tool"
                )
            agent = UUID(saved["id"])
            await give(requester, "agent", str(agent), "user", str(fx.manager_id), "consumer")
        await checked(
            manager,
            "POST",
            f"/api/rooms/{fx.room_id}/agents",
            201,
            json={"agent_id": str(agent), "role": "member"},
        )
        credential = await _expired_binding(requester, fx, tool)
    async with fx.db() as db:
        hosts = await db.scalar(select(Credential.allowed_hosts).where(Credential.id == credential))
        if hosts != ["openapi.naver.com"]:
            raise AssertionError("The news credential must have the registered destination only")
    async with open_client(settings) as fga:
        queries = [
            CheckQuery(user=f"user:{fx.requester_id}", relation="can_run", object=f"agent:{agent}"),
            CheckQuery(user=f"user:{fx.requester_id}", relation="can_use", object=f"tool:{tool}"),
            CheckQuery(
                user=f"user:{fx.requester_id}",
                relation="can_use",
                object=f"credential:{credential}",
            ),
            CheckQuery(
                user=f"user:{fx.manager_id}", relation="can_use", object=f"credential:{credential}"
            ),
        ]
        if tuple(await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")) != (
            True,
            True,
            True,
            False,
        ):
            raise AssertionError("The requester must have sole use of the bound credential")
    return agent


async def repair_connection(fx: WorkFixture, agent: UUID) -> None:
    async with fx.db() as db:
        metadata = (
            await db.scalars(
                select(ConversationRun.metadata_json)
                .join(RoomQuestionWait, RoomQuestionWait.run_id == ConversationRun.id)
                .join(RoomAssignment, RoomAssignment.id == RoomQuestionWait.assignment_id)
                .where(
                    RoomQuestionWait.room_id == fx.room_id,
                    RoomQuestionWait.kind == "connection",
                    RoomQuestionWait.status == "pending",
                    RoomQuestionWait.target_user_id == fx.requester_id,
                    RoomAssignment.agent_id == agent,
                    RoomAssignment.is_current.is_(True),
                    ConversationRun.status == "interrupted",
                )
            )
        ).one()
    if not metadata:
        raise AssertionError("No native connection interrupt for this requester")
    tool = UUID(metadata["room_connection_tool_id"])
    credential = UUID(metadata["room_connection_credential_id"])
    async with fx.client("requester") as requester:
        mine = (
            await checked(
                requester, "GET", "/api/credential-bindings", 200, params={"resource_type": "tool"}
            )
        ).json()
        if [row["credential_id"] for row in mine if row["resource_id"] == str(tool)] != [
            str(credential)
        ]:
            raise AssertionError("The pending run must point to the requester's original binding")
        path = f"/api/credentials/{credential}"
        current = await checked(requester, "GET", path, 200)
        if current.json()["status"] != "expired":
            raise AssertionError("The original connection is no longer expired")
        repaired = (
            await checked(
                requester,
                "PATCH",
                path,
                200,
                headers={"If-Match": current.headers["etag"]},
                json={"status": "active"},
            )
        ).json()
        if repaired["id"] != str(credential) or repaired["status"] != "active":
            raise AssertionError("The requester could not restore the original credential")
