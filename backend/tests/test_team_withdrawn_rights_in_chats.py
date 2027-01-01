"""A chat and its page leave a report out once its sender may not use what it was written with."""

from __future__ import annotations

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
from app.models.skill import AgentSkillLink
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


@prepared
@pytest.mark.parametrize("key", ["renewed", "disabled", "deleted"])
async def test_a_report_of_a_skill_goes_with_the_key_of_the_skill(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    async def verify(_db: Any, _ctx: Any, skill: Any, **_: Any) -> evidence.Evidence:
        tree, one = evidence.digest_package_files(evidence.files(skill)), UUID(int=1)
        until = datetime(2099, 1, 1, tzinfo=UTC)
        return evidence.Evidence(one, one, one, "1", "s", "p", "r", "d", tree, one, until, "active")

    monkeypatch.setattr(evidence, "verify", verify)
    words = "---\nname: sum-up\ndescription: 요약\n---\n요약해 주세요."
    made = TextSkillCreation(name="요약", slug="sum-up", description="요약", content=words)
    async with TestSession() as db:
        skill, used = await create_test_text_skill(db, made, OWNER), _account(OWNER, "스킬 키")
        asks = {"key": "k", "definition_key": "t", "required": False}
        skill.credential_requirements = [{**asks, "env_map": {"K": "api_key"}}]
        db.add_all([used, AgentSkillLink(agent_id=(await _helper(db, team)).id, skill_id=skill.id)])
        await db.flush()
        uses = SkillCredentialBinding(
            skill_id=skill.id,
            user_id=OWNER.user_id,
            requirement_key="k",
            credential_id=used.id,
            scope="skill",
        )
        db.add(uses)
        await db.commit()
    team.told(_says(SUMS_UP))
    assert (await team.chat.ask("시장 조사")).status == "completed"
    assert await team.states() == ["consumed"]
    async with TestSession() as db:
        mine = await db.get_one(Credential, used.id)
        if key == "renewed":
            mine.data_encrypted = "y"
        elif key == "disabled":
            mine.status = "disabled"
        else:
            await db.execute(delete(SkillCredentialBinding))
            await db.delete(mine)
        await db.commit()
    assert await _shown_and_told(team) == (key == "renewed")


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
    page, path = team.chat, f"/api/agents/{helper}"
    tag = (await page.client.get(path)).headers["etag"]
    nothing = {"tool_ids": [], "remove_hidden_links": True}
    removed = await page.client.put(path, json=nothing, headers={"If-Match": tag})
    assert removed.status_code == 200, removed.text
    async with TestSession() as db:
        assert await db.scalar(select(AgentToolLink.tool_id)) is None
    assert await _shown_and_told(team) != taken
