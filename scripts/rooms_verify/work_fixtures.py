"""Verified identities, actor-scoped transactions and a closed 3-2 message fixture."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

import httpx
from room_http import checked, give, login, roster
from sqlalchemy.ext.asyncio import AsyncSession
from work_fixture_seed import FixtureIdentities, seed_identities

from app.authz.client import CheckQuery, open_client
from app.authz.org_context import OrgContext
from app.authz.room_membership import confirmed_periods
from app.config import settings
from app.database import tenant_session
from app.models.room import RoomMemberPeriod

if TYPE_CHECKING:
    from app.models.room_work import RoomRequest

Role = Literal["requester", "manager", "outsider"]
PROMPT = "승인된 합성 요청을 처리하는 협업방 검증 에이전트입니다."


def _script_prompt(marker: str) -> str:
    if not re.fullmatch(r"E2E_[A-Z0-9_]{1,80}", marker):
        raise ValueError("Expected a named scripted model scenario")
    return f"{PROMPT}\n<rooms-acceptance-script>{marker}</rooms-acceptance-script>"


@asynccontextmanager
async def _client(api: str, ids: FixtureIdentities, role: Role) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=api, timeout=25, trust_env=False) as client:
        await login(client, ids.accounts[role], str(ids.org_id))
        yield client


async def _make_room(
    manager: httpx.AsyncClient, requester_id: UUID, agents: Sequence[UUID]
) -> tuple[UUID, str]:
    created = (
        await checked(manager, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
    ).json()
    if created["projection_status"] != "confirmed":
        raise AssertionError("The room owner was not confirmed by the authorization service")
    room = created["id"]
    grant_id = await give(manager, "room", room, "user", str(requester_id), "member")
    for agent in agents:
        await checked(
            manager,
            "POST",
            f"/api/rooms/{room}/agents",
            201,
            json={"agent_id": str(agent), "role": "member"},
        )
    return UUID(room), grant_id


@dataclass(frozen=True, slots=True)
class WorkFixture:
    api_base: str
    identities: FixtureIdentities = field(repr=False)
    room_id: UUID
    room_grant_id: str
    agent_a: UUID
    agent_b: UUID
    agent_c: UUID
    agent_grants: dict[UUID, str]

    @property
    def requester_id(self) -> UUID:
        return UUID(self.identities.accounts["requester"]["id"])

    @property
    def manager_id(self) -> UUID:
        return UUID(self.identities.accounts["manager"]["id"])

    @property
    def outsider_id(self) -> UUID:
        return UUID(self.identities.accounts["outsider"]["id"])

    @property
    def tenant_id(self) -> UUID:
        return self.identities.tenant_id

    @property
    def org_id(self) -> UUID:
        return self.identities.org_id

    @property
    def other_org_id(self) -> UUID:
        return self.identities.other_org_id

    def actor(self, role: Role = "requester") -> OrgContext:
        return OrgContext(self.org_id, self.tenant_id, UUID(self.identities.accounts[role]["id"]))

    def client(self, role: Role = "requester") -> AbstractAsyncContextManager[httpx.AsyncClient]:
        return _client(self.api_base, self.identities, role)

    @asynccontextmanager
    async def db(self, role: Role = "requester") -> AsyncIterator[AsyncSession]:
        async with tenant_session(self.actor(role)) as db:
            yield db
            await db.commit()

    async def sibling_room(self) -> WorkFixture:
        async with self.client("manager") as client:
            room, grant = await _make_room(
                client, self.requester_id, (self.agent_a, self.agent_b, self.agent_c)
            )
        return replace(self, room_id=room, room_grant_id=grant)

    async def other_room(self) -> WorkFixture:
        """An empty room for checking cross-organization reads by the same user."""
        ids = replace(self.identities, org_id=self.other_org_id, other_org_id=self.org_id)
        async with _client(self.api_base, ids, "manager") as client:
            room, grant = await _make_room(client, self.requester_id, ())
        return replace(self, identities=ids, room_id=room, room_grant_id=grant, agent_grants={})

    async def configure_script(self, agent: UUID, marker: str) -> None:
        if agent not in self.agent_grants:
            raise ValueError("Only the fixture's own agents can be configured")
        prompt = _script_prompt(marker)
        async with self.client("manager") as manager:
            saved = await checked(
                manager,
                "PUT",
                f"/api/agents/{agent}",
                200,
                json={"system_prompt": prompt},
            )
            if saved.json()["system_prompt"] != prompt:
                raise AssertionError("The scripted scenario was not saved on the fixture agent")

    async def approved(
        self, *, agent_ids: Sequence[UUID] | None = None, role: Role = "requester"
    ) -> UUID:
        """Insert the sole 3-2 synthetic message under its author's ordinary database role."""
        from app.conversation_gate.policy import read_admission_policy
        from app.conversation_gate.room_delivery import (
            ROOM_ASSIGNMENT_FIXTURE_TEXT,
            room_message_digest,
            room_policy_semantic_digest,
        )
        from app.models.room_work import RoomMessage

        targets = [self.agent_a] if agent_ids is None else list(agent_ids)
        if len(targets) != len(set(targets)) or set(targets) - self.agent_grants.keys():
            raise ValueError("Expected distinct fixture agent IDs")
        actor = self.actor(role)
        message_id = uuid4()
        async with self.db(role) as db:
            period_id = (
                await db.scalars(
                    confirmed_periods(self.tenant_id, self.org_id, self.room_id, datetime.now(UTC))
                    .with_only_columns(RoomMemberPeriod.id)
                    .where(RoomMemberPeriod.user_id == actor.user_id)
                )
            ).one()
            policy = await read_admission_policy(db, self.tenant_id)
            row = RoomMessage(
                id=message_id,
                tenant_id=self.tenant_id,
                org_id=self.org_id,
                room_id=self.room_id,
                thread_id=message_id,
                author_user_id=actor.user_id,
                member_period_id=period_id,
                client_request_id=message_id.hex,
                body=ROOM_ASSIGNMENT_FIXTURE_TEXT,
                target_agent_ids=sorted(str(target) for target in targets),
                policy_version=policy.version,
                policy_semantic_digest=room_policy_semantic_digest(policy),
                detector_version=policy.detector_version,
            )
            row.body_digest = room_message_digest(row)
            db.add(row)
        return message_id

    async def admit(
        self, message_id: UUID, agent_ids: Sequence[UUID], *, role: Role = "requester"
    ) -> RoomRequest:
        from app.services.room_work import admit_room_request

        async with self.db(role) as db:
            return await admit_room_request(
                db, self.actor(role), message_id=message_id, agent_ids=list(agent_ids)
            )


async def _verify_access(fx: WorkFixture) -> None:
    ids = (fx.agent_a, fx.agent_b, fx.agent_c)
    async with open_client(settings) as fga:
        queries = [
            CheckQuery(user=f"user:{actor}", relation="can_run", object=f"agent:{agent}")
            for actor in (fx.manager_id, fx.requester_id, fx.outsider_id)
            for agent in ids
        ]
        checks = await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")
        if tuple(checks) != (True,) * 6 + (False,) * 3:
            raise AssertionError("Agent owner/grant/outsider permissions disagree with OpenFGA")
    async with fx.client("requester") as requester, fx.client("outsider") as outsider:
        room = (await checked(requester, "GET", f"/api/rooms/{fx.room_id}", 200)).json()
        if room["owner_user_id"] != str(fx.manager_id):
            raise AssertionError("The requester must participate in another user's room")
        members = await roster(requester, str(fx.room_id))
        if {UUID(item["agent_id"]) for item in members["agents"]} != set(ids):
            raise AssertionError("The room roster differs from its three confirmed agents")
        await checked(outsider, "GET", f"/api/rooms/{fx.room_id}", 404)


async def build_fixture(api_base: str, scenario: str, *, office: bool = False) -> WorkFixture:
    ids = await seed_identities(api_base, office=office)
    requester = UUID(ids.accounts["requester"]["id"])
    agents = []
    grants = {}
    async with _client(api_base, ids, "manager") as manager:
        for name, mode in (("A", "fixed"), ("B", "per_user"), ("C", "fixed")):
            config = {}
            if scenario == "approval" and name == "B":
                # Exercise the interrupt inside the app's own question tool.
                # The other fixture agents pause in the approval middleware.
                config["middleware_configs"] = [
                    {"type": "human_in_the_loop", "params": {"interrupt_on": {"ask_user": False}}}
                ]
            if (scenario.startswith("approval") and name in ("A", "C")) or (
                scenario in ("visibility", "browser") and name == "A"
            ):
                decisions = ["approve", "reject"] if name == "A" else ["approve"]
                config = {
                    "system_prompt": _script_prompt("E2E_TOOL_GROUP"),
                    "middleware_configs": [
                        {
                            "type": "human_in_the_loop",
                            "params": {
                                "interrupt_on": {
                                    "resolve_relative_date": {"allowed_decisions": decisions}
                                }
                            },
                        }
                    ],
                }
            agent = (
                await checked(
                    manager,
                    "POST",
                    "/api/agents",
                    201,
                    json={
                        "name": f"룸 검수 {name}",
                        "system_prompt": PROMPT,
                        "model_id": str(ids.model_id),
                        "identity_mode": mode,
                        **config,
                    },
                )
            ).json()
            agent_id = UUID(agent["id"])
            grants[agent_id] = await give(
                manager, "agent", str(agent_id), "user", str(requester), "consumer"
            )
            agents.append(agent_id)
        room, room_grant = await _make_room(manager, requester, agents)
    a, b, c = agents
    fx = WorkFixture(api_base, ids, room, room_grant, a, b, c, grants)
    await _verify_access(fx)
    return fx
