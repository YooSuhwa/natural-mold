"""Configure a real Room agent with approval required for the read-only clock tool."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from app.authz.client import CheckQuery, open_client
from app.config import settings
from app.models.tool import AgentToolLink, Tool
from room_http import checked, give
from sqlalchemy import select
from work_fixtures import _script_prompt

if TYPE_CHECKING:
    import httpx
    from work_fixtures import WorkFixture

_CLOCK = "builtin:current_datetime"


async def _register_clock(manager: httpx.AsyncClient, fx: WorkFixture) -> UUID:
    definition = (await checked(manager, "GET", f"/api/tool-types/{_CLOCK}", 200)).json()
    if definition["key"] != _CLOCK or definition["parameters"] or definition["requires_credential"]:
        raise AssertionError("The product catalog must offer the parameterless clock")
    created = (
        await checked(
            manager,
            "POST",
            "/api/tools",
            201,
            json={"definition_key": _CLOCK, "name": "현재 시각 확인", "parameters": {}},
        )
    ).json()
    clock = UUID(created["id"])
    catalog = await checked(
        manager, "GET", "/api/tools", 200, params={"definition_key": _CLOCK, "enabled": True}
    )
    if not any(
        row["id"] == str(clock)
        and row["user_id"] == str(fx.manager_id)
        and row["registration_state"] == "approved"
        for row in catalog.json()
    ):
        raise AssertionError("The manager could not select their approved clock tool")
    return clock


async def create_clock_agent(fx: WorkFixture) -> UUID:
    middleware = [
        {
            "type": "human_in_the_loop",
            "params": {
                "interrupt_on": {"current_datetime": {"allowed_decisions": ["approve", "reject"]}}
            },
        },
    ]
    async with fx.client("manager") as manager:
        clock = await _register_clock(manager, fx)
        saved = (
            await checked(
                manager,
                "POST",
                "/api/agents",
                201,
                json={
                    "name": "승인 후 현재 시각 확인",
                    "system_prompt": _script_prompt("E2E_ROOM_CLOCK_APPROVAL"),
                    "model_id": str(fx.identities.model_id),
                    "tool_ids": [str(clock)],
                    "identity_mode": "fixed",
                    "middleware_configs": middleware,
                },
            )
        ).json()
        if [row["id"] for row in saved["tools"]] != [str(clock)] or saved[
            "middleware_configs"
        ] != middleware:
            raise AssertionError("The agent did not retain the single approved clock binding")
        agent = UUID(saved["id"])
        await give(manager, "agent", str(agent), "user", str(fx.requester_id), "consumer")
        await checked(
            manager,
            "POST",
            f"/api/rooms/{fx.room_id}/agents",
            201,
            json={"agent_id": str(agent), "role": "member"},
        )
    async with fx.db("manager") as db:
        link = (
            await db.execute(
                select(
                    AgentToolLink.tool_id,
                    AgentToolLink.link_status,
                    Tool.user_id,
                    Tool.org_id,
                    Tool.tenant_id,
                    Tool.is_system,
                )
                .join(Tool, Tool.id == AgentToolLink.tool_id)
                .where(AgentToolLink.agent_id == agent)
            )
        ).one()
        if link != (clock, "active", fx.manager_id, fx.org_id, fx.tenant_id, False):
            raise AssertionError("The persisted clock binding has a different owner or scope")
    async with open_client(settings) as fga:
        queries = [
            CheckQuery(user=f"agent:{agent}", relation="can_use", object=f"tool:{clock}"),
            CheckQuery(user=f"user:{fx.requester_id}", relation="can_run", object=f"agent:{agent}"),
            CheckQuery(user=f"user:{fx.requester_id}", relation="can_use", object=f"tool:{clock}"),
        ]
        if tuple(await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")) != (
            True,
            True,
            False,
        ):
            raise AssertionError("The clock must be delegated only through the fixed agent")
    return agent
