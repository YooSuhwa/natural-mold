"""A chat and its page leave a report out once its sender may not use what it was written with."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import delete, select

from app.authz.delegation_links import DelegationScope
from app.authz.delegation_validator import validate_delegations
from app.authz.service import AuthzService
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.skills.creation import TextSkillCreation
from app.skills.intake import evidence
from tests.authz.f03_support import GraphFake
from tests.authz.unit_scope_fixture import create_test_text_skill, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.execution_contract.test_access_many_tools import _account
from tests.test_team_in_chats import REPORT, TeamChat, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import SUMS_UP, _ask, _told, prepared
from tests.test_team_withdrawn_in_chats import plain_ids as plain_ids
from tests.test_team_withdrawn_on_screen import _open

OWNER = unit_context(TEST_USER_ID)


async def _shown_and_told(team: TeamChat) -> bool:
    """Whether the page shows the report and the next questions are asked with it."""
    first, shown = len(team.asked), SUMS_UP in (await _open(team.chat)).said("assistant")
    await _ask(team.chat, "하나", "둘")
    told = _told(team.asked[first:], REPORT)
    assert told == _told(team.asked[first:], SUMS_UP) == ([0, 1] if shown else [])
    return shown


async def _helper(db: Any, team: TeamChat) -> Agent:
    return (await db.scalars(select(Agent).where(Agent.id != team.chat.agent_id))).one()


@dataclass
class Linked:
    skill: UUID
    used: UUID
    other: UUID


async def link_skill(
    monkeypatch: pytest.MonkeyPatch, *agents: UUID, connected: bool = True
) -> Linked:
    """Each of ``agents`` has a skill that asks for a key and works without it."""

    async def verify(_db: Any, _ctx: Any, skill: Any, **_: Any) -> evidence.Evidence:
        tree, one = evidence.digest_package_files(evidence.files(skill)), UUID(int=1)
        until = datetime(2099, 1, 1, tzinfo=UTC)
        return evidence.Evidence(one, one, one, "1", "s", "p", "r", "d", tree, one, until, "active")

    monkeypatch.setattr(evidence, "verify", verify)
    words = "---\nname: sum-up\ndescription: 요약\n---\n요약해 주세요."
    made = TextSkillCreation(name="요약", slug="sum-up", description="요약", content=words)
    async with TestSession() as db:
        skill = await create_test_text_skill(db, made, OWNER)
        skill.credential_requirements = [_asks("k")]
        used, other = _account(OWNER, "스킬 키"), _account(OWNER, "다른 키")
        db.add_all([used, other])
        db.add_all(AgentSkillLink(agent_id=agent, skill_id=skill.id) for agent in agents)
        await db.flush()
        if connected:
            db.add(_connects(skill.id, "k", used.id))
        await db.commit()
        return Linked(skill.id, used.id, other.id)


def _asks(key: str) -> dict[str, Any]:
    asks = {"key": key, "definition_key": "t", "required": False}
    return {**asks, "env_map": {key.upper(): "api_key"}}


def _connects(skill: UUID, requirement: str, key: UUID) -> SkillCredentialBinding:
    return SkillCredentialBinding(
        skill_id=skill,
        user_id=OWNER.user_id,
        requirement_key=requirement,
        credential_id=key,
        scope="skill",
    )


@prepared
@pytest.mark.parametrize(
    ("connected", "change", "stays"),
    [
        (True, "renewed", True),
        (True, "edited", True),
        (True, "disabled", False),
        (True, "disabled, another key", False),
        (True, "deleted, another key", False),
        (False, "edited", True),
        (False, "inspected again", True),
        (False, "goes without", True),
        (False, "asks for more", True),
    ],
)
async def test_a_report_of_a_skill_goes_with_the_key_that_was_used(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, connected: bool, change: str, stays: bool
) -> None:
    async with TestSession() as db:
        helper = (await _helper(db, team)).id
    linked = await link_skill(monkeypatch, helper, connected=connected)
    team.told(_says(SUMS_UP))
    assert (await team.chat.ask("시장 조사")).status == "completed"
    assert await team.states() == ["consumed"]
    async with TestSession() as db:
        key = await db.get_one(Credential, linked.used)
        skill = await db.get_one(Skill, linked.skill)
        if change == "renewed":
            key.data_encrypted = "y"
        elif change == "edited":
            skill.description = "더 짧게 요약"
        elif change == "inspected again":
            inspected = evidence.Evidence.plan
            monkeypatch.setattr(evidence.Evidence, "plan", lambda e: {**inspected(e), "again": 1})
        elif change == "asks for more":
            skill.credential_requirements = [_asks("k"), _asks("j")]
        elif "disabled" in change:
            key.status = "disabled"
        elif "deleted" in change:
            await db.execute(delete(SkillCredentialBinding))
            await db.delete(key)
        if "another key" in change:
            await db.execute(delete(SkillCredentialBinding))
            db.add(_connects(linked.skill, "k", linked.other))
        await db.commit()
    if change == "goes without":
        await _set(team, helper, skill_ids=[])
    assert await _shown_and_told(team) == stays


async def _set(team: TeamChat, agent: UUID, **settings: Any) -> None:
    path = f"/api/agents/{agent}"
    tag = (await team.chat.client.get(path)).headers["etag"]
    saved = await team.chat.client.put(path, json=settings, headers={"If-Match": tag})
    assert saved.status_code == 200, saved.text


@prepared
@pytest.mark.parametrize("taken", [True, False])
async def test_a_report_stays_out_when_a_tool_that_was_taken_away_is_removed(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    """The tool went to someone else, who shares it with the person or does not."""
    fake = GraphFake()
    authz = AuthzService(fake, mode="enforce", enforce_types=frozenset({"tool"}))
    monkeypatch.setattr("app.authz.runtime._current", authz)
    async with TestSession() as db:
        helper = (await _helper(db, team)).id
        tool = Tool(
            org_id=OWNER.org_id,
            tenant_id=OWNER.tenant_id,
            user_id=OWNER.user_id,
            definition_key="builtin:calculator",
            name="계산기",
            parameters={},
        )
        db.add(tool)
        await db.flush()
        db.add(AgentToolLink(agent_id=helper, tool_id=tool.id, delegated_by=OWNER.user_id))
        await db.commit()
    team.told(_says(SUMS_UP))
    assert (await team.chat.ask("시장 조사")).status == "completed"
    assert await team.states() == ["consumed"]

    if not taken:
        fake.allowed.add((f"user:{OWNER.user_id}", "can_use", f"tool:{tool.id}"))
    async with TestSession() as db:
        other = User(email="other@example.test", name="다른 사람", hashed_password="x")
        db.add(other)
        await db.flush()
        (await db.get_one(Tool, tool.id)).user_id = other.id
        await db.flush()
        scope = DelegationScope(OWNER.org_id, frozenset({("tool", tool.id)}))
        report = await validate_delegations(db, scope, authz=authz, trigger="ownership_transfer")
        assert len(report.broken) == taken
        await db.commit()
    await _set(team, helper, tool_ids=[], remove_hidden_links=True)
    async with TestSession() as db:
        assert await db.scalar(select(AgentToolLink.tool_id)) is None
    assert await _shown_and_told(team) != taken
