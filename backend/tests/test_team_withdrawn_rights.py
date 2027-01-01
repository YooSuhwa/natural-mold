"""What was written with a tool or a skill is read again only while the right to it holds."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.execution_access import Pins, check_access
from app.authz.run_decisions import run_decision_scope
from app.authz.service import AuthzService
from app.authz.skill_execution_pins import skill_definition
from app.authz.tool_definitions import DefinitionPin
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.execution_contract import Participant
from app.models.marketplace import SkillCredentialBinding
from app.models.organization import Organization, Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_intake import SkillInstallation
from app.models.user import User
from app.skills.creation import TextSkillCreation
from app.skills.intake import evidence, scanner
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.g01_support import enforce
from tests.authz.unit_scope_fixture import create_test_text_skill
from tests.execution_contract.test_access import running
from tests.execution_contract.test_access_many_tools import KINDS, _account
from tests.execution_contract.test_inspected_dispatch import installed
from tests.skill_intake.test_workflow import KEY, run_job, safe
from tests.test_async_tasks import OWNER

WORDS = "---\nname: sum-up\ndescription: 요약\n---\n요약해 주세요."
ASKED = {
    "tool": ("can_use", "tool"),
    "mcp": ("can_invoke", "mcp_tool"),
    "skill": ("can_use", "skill"),
}


@dataclass
class Used:
    """Something that an agent used without a key, and the pin that was kept of it."""

    reader: UUID
    agent: UUID
    row: Any
    link: Any
    holder: Any
    pins: Pins

    async def now(self, db: AsyncSession) -> str:
        code = (await check_access(db, self.reader, "publish", self.pins, again=True)).code
        await db.commit()
        return code


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every skill passes its inspection."""

    async def verify(*_args: Any, **_kwargs: Any) -> Any:
        return _Passed()

    monkeypatch.setattr(evidence, "verify", verify)


class _Passed:
    def plan(self) -> dict[str, Any]:
        return {"inspection": "passed"}


async def _used(db: AsyncSession, kind: str) -> Used:
    _, actor = await running(db)
    assert actor.actor_agent_id
    if kind != "skill":
        one = (await KINDS[kind](db, OWNER, actor.actor_agent_id, 1))[0]
        pin = one.pin.definition
        row, link, holder = one.tool, one.link, one.server or one.tool
    else:
        row = holder = await _skill(db)
        link = AgentSkillLink(agent_id=actor.actor_agent_id, skill_id=row.id)
        db.add(link)
        pin = DefinitionPin("skill", row.id, "the version before", False)
    assert pin
    await db.commit()
    used = Used(actor.participant_id, actor.actor_agent_id, row, link, holder, Pins(OWNER, (pin,)))
    assert await used.now(db) == "allow"
    return used


async def _skill(db: AsyncSession, *requirements: dict[str, Any]) -> Skill:
    made = TextSkillCreation(name="요약", slug="sum-up", description="요약", content=WORDS)
    skill = await create_test_text_skill(db, made, OWNER)
    skill.credential_requirements = list(requirements)
    return skill


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("kind", ASKED)
@pytest.mark.parametrize(
    "gone", ["changed", "detached", "broken", "deleted", "its server", "another organization"]
)
async def test_only_what_is_still_there_may_be_read_again(
    db: AsyncSession, kind: str, gone: str
) -> None:
    used = await _used(db, kind)
    if gone == "changed":
        used.row.name = "새 이름"
        used.link.required = True
    elif gone == "broken":
        used.link.link_status = "broken"
    elif gone == "another organization":
        other = Organization(tenant_id=OWNER.tenant_id, name="다른 조직", slug="other")
        db.add(other)
        await db.flush()
        used.holder.org_id = other.id
    else:
        await db.delete(used.link)
        await db.flush()
        if gone != "detached":
            await db.delete(used.row)
        if gone == "its server" and used.holder is not used.row:
            await db.flush()
            await db.delete(used.holder)
    await db.commit()
    assert await used.now(db) == ("allow" if gone in ("changed", "detached") else "denied")


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize(
    ("kind", "key"),
    [
        ("tool", "tool:{0.row.id}"),
        ("mcp", "mcp:{0.row.id}"),
        ("mcp", "mcp_server:{0.holder.id}"),
        ("skill", "skill:{0.row.id}"),
    ],
)
async def test_what_the_company_switched_off_may_not_be_read_again(
    db: AsyncSession, kind: str, key: str
) -> None:
    used = await _used(db, kind)
    off = ResourcePolicy(
        tenant_id=OWNER.tenant_id, resource_key=key.format(used), resource_name="끔", enabled=False
    )
    db.add(off)
    await db.commit()
    assert await used.now(db) == "denied"


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("kind", ASKED)
@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize(
    ("identity", "link", "asks"),
    [
        ("fixed", "active", False),
        ("fixed", "removed", True),
        ("per_user", "active", True),
        ("per_user", "removed", True),
    ],
)
async def test_what_someone_else_shares_may_be_read_again_while_it_is_shared(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    shared: bool,
    identity: str,
    link: str,
    asks: bool,
) -> None:
    """What is attached to an agent with a fixed account is its own until the link breaks."""
    used = await _used(db, kind)
    await _belongs_to_someone_else(db, used)
    (await db.get_one(Agent, used.agent)).identity_mode = identity
    if link == "removed":
        await db.delete(used.link)
    await db.commit()
    permission, name = ASKED[kind]
    right = (f"user:{OWNER.user_id}", permission, f"{name}:{used.row.id}")
    enforce(monkeypatch, *([right] if shared else []))
    assert await used.now(db) == ("allow" if shared or not asks else "denied")


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("kind", ASKED)
@pytest.mark.parametrize("everyone", [True, False])
async def test_where_nothing_is_shared_only_what_is_everyone_s_may_be_read_again(
    db: AsyncSession, kind: str, everyone: bool
) -> None:
    used = await _used(db, kind)
    await _belongs_to_someone_else(db, used)
    if everyone:
        used.holder.is_system = True
        used.holder.org_id = used.holder.tenant_id = None
        if kind == "tool":
            used.holder.user_id = None
    await db.delete(used.link)
    await db.commit()
    assert await used.now(db) == ("allow" if everyone else "denied")


async def _belongs_to_someone_else(db: AsyncSession, used: Used) -> None:
    used.holder.user_id = (await _someone_else(db)).id


async def _someone_else(db: AsyncSession) -> User:
    one = uuid4()
    other = User(id=one, email=f"{one}@example.test", name="다른 사람", hashed_password="x")
    db.add(other)
    await db.flush()
    return other


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("kind", ASKED)
async def test_what_was_taken_back_stays_out_when_the_agent_goes_on_without_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    used = await _used(db, kind)
    await _belongs_to_someone_else(db, used)
    used.link.link_status = "broken"
    await db.commit()
    enforce(monkeypatch)
    assert await used.now(db) == "denied"
    await db.delete(used.link)
    await db.commit()
    assert await used.now(db) == "denied"


async def test_the_right_is_asked_anew_within_one_request(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    used = await _used(db, "tool")
    await _belongs_to_someone_else(db, used)
    await db.delete(used.link)
    await db.commit()
    with run_decision_scope():
        enforce(monkeypatch, (f"user:{OWNER.user_id}", "can_use", f"tool:{used.row.id}"))
        assert await used.now(db) == "allow"
        enforce(monkeypatch)
        assert await used.now(db) == "denied"


async def test_nothing_is_taken_away_while_the_right_cannot_be_asked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    used = await _used(db, "tool")
    await _belongs_to_someone_else(db, used)
    await db.delete(used.link)
    await db.commit()
    silent = AuthzService(RecordingClient(unavailable=True), mode="enforce")
    monkeypatch.setattr(runtime, "_current", silent)
    assert await used.now(db) == "held"


def _asks_for(key: str, *, required: bool) -> dict[str, Any]:
    return {
        "key": key,
        "definition_key": "t",
        "required": required,
        "env_map": {"K": "api_key"},
        "fields": ["api_key"],
    }


@dataclass
class Keyed:
    """A skill that was used with a key, or with none, and the pin that was kept of it."""

    reader: UUID
    pins: Pins
    skill: Skill
    link: AgentSkillLink
    key: Credential
    other: Credential
    uses: SkillCredentialBinding | None

    async def now(self, db: AsyncSession) -> str:
        code = (await check_access(db, self.reader, "publish", self.pins, again=True)).code
        await db.commit()
        return code


async def _keyed(db: AsyncSession, *, required: bool, used: bool, named: bool) -> Keyed:
    """``named``: whether the pin names the key, as one that was made before this does not."""
    _, actor = await running(db)
    assert actor.actor_agent_id
    skill = await _skill(db, _asks_for("k", required=required))
    key, other = _account(OWNER, "스킬 키"), _account(OWNER, "다른 키")
    link = AgentSkillLink(agent_id=actor.actor_agent_id, skill_id=skill.id)
    db.add_all([key, other, link])
    await db.flush()
    uses = _connects(skill, "k", key) if used else None
    db.add_all([uses] if uses else [])
    await db.commit()
    await db.refresh(link, ["skill"])
    pin = await skill_definition(db, OWNER, OWNER.user_id, link, _Passed().plan())
    assert pin.keys == ((key.id,) if used else ())
    pin = pin if named else replace(pin, keys=None)
    await db.commit()
    kept = Keyed(actor.participant_id, Pins(OWNER, (pin,)), skill, link, key, other, uses)
    assert await kept.now(db) == "allow"
    return kept


def _connects(skill: Skill, requirement: str, key: Credential) -> SkillCredentialBinding:
    return SkillCredentialBinding(
        skill_id=skill.id,
        user_id=OWNER.user_id,
        requirement_key=requirement,
        credential_id=key.id,
        scope="skill",
    )


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("names", [True, False])
@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize(
    ("change", "named", "unnamed"),
    [
        ("renewed", True, True),
        ("signed out", True, True),
        ("expired", True, True),
        ("updated", True, True),
        ("goes without", True, True),
        ("asks for more", True, False),
        ("another key", True, True),
        ("disconnected", True, False),
        ("disabled", False, False),
        ("deleted", False, False),
        ("someone else's", False, False),
        ("disabled, goes without", False, False),
        ("disabled, another key", False, True),
        ("deleted, another key", False, True),
    ],
)
async def test_what_a_skill_wrote_may_be_read_again_while_its_key_is_connected(
    db: AsyncSession, names: bool, required: bool, change: str, named: bool, unnamed: bool
) -> None:
    """A pin that does not name the key cannot tell it from another one, nor from a new one that
    is missing."""
    used = await _keyed(db, required=required, used=True, named=names)
    key, uses = used.key, used.uses
    assert uses
    if change == "renewed":
        key.data_encrypted = "y"
    if change in ("signed out", "expired", "disabled") or change.startswith("disabled"):
        key.status = {"signed out": "auth_needed", "expired": "expired"}.get(change, "disabled")
    if change == "updated":
        used.skill.description = "더 짧게 요약"
    if change == "asks for more":
        used.skill.credential_requirements = [
            _asks_for("k", required=required),
            _asks_for("j", required=False),
        ]
    if change == "someone else's":
        key.user_id = (await _someone_else(db)).id
    if "another key" in change:
        uses.credential_id = used.other.id
    if change in ("deleted", "disconnected"):
        await db.delete(uses)
    await db.flush()
    if "deleted" in change:
        await db.delete(key)
    if "goes without" in change:
        await db.delete(used.link)
    await db.commit()
    assert await used.now(db) == ("allow" if (named if names else unnamed) else "denied")


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(
    "change", ["nothing", "updated", "goes without", "asks for more", "connected", "inspected"]
)
async def test_what_a_skill_wrote_without_a_key_is_read_again_without_one(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, named: bool, change: str
) -> None:
    """Where the pin does not say that there was no key, only the same version tells."""
    used = await _keyed(db, required=False, used=False, named=named)
    if change == "updated":
        used.skill.description = "더 짧게 요약"
    elif change == "goes without":
        await db.delete(used.link)
    elif change == "asks for more":
        used.skill.credential_requirements = [
            _asks_for("k", required=False),
            _asks_for("j", required=True),
        ]
    elif change == "connected":
        db.add(_connects(used.skill, "k", used.key))
    elif change == "inspected":
        monkeypatch.setattr(_Passed, "plan", lambda _: {"inspection": "passed again"})
    await db.commit()
    stays = named or change in ("nothing", "connected")
    assert await used.now(db) == ("allow" if stays else "denied")


async def _inspected(
    client: Any, db: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> tuple[Pins, UUID, UUID]:
    """A skill that was installed after its inspection, and used."""
    run, fence, _, proof, _ = await installed(client, db, tmp_path, monkeypatch)
    link = (await db.scalars(select(AgentSkillLink))).one()
    await db.refresh(link, ["skill"])
    pin = await skill_definition(db, fence.tenant, run.user_id, link, proof.plan())
    reader = await db.scalar(select(Participant.participant_id).where(Participant.run_id == run.id))
    assert reader
    await db.commit()
    return Pins(fence.tenant, (pin,)), reader, pin.resource_id


async def _may_read(db: AsyncSession, reader: UUID, pins: Pins) -> str:
    code = (await check_access(db, reader, "publish", pins, again=True)).code
    await db.commit()
    return code


async def _change(client: Any, skill_id: UUID) -> None:
    path = f"/api/skills/{skill_id}/files/notes.md"
    changed = await client.put(path, json={"content": "더 짧게 정리합니다."}, headers=KEY)
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize(
    ("stop", "changed"),
    [
        ("held", False),
        ("touched", False),
        ("company", False),
        ("company", True),
        ("switched off", False),
        ("switched off", True),
    ],
)
async def test_what_a_skill_wrote_is_left_out_when_the_skill_is_stopped(
    client: Any,
    db: AsyncSession,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    stop: str,
    changed: bool,
) -> None:
    """``touched``: its files are not those that were inspected. ``changed``: it also waits for
    the inspection of a change."""
    pins, reader, skill_id = await _inspected(client, db, tmp_path, monkeypatch)
    if changed:
        await _change(client, skill_id)
    assert await _may_read(db, reader, pins) == "allow"
    if stop == "touched":
        skill = await db.get_one(Skill, skill_id)
        assert skill.storage_path
        written = evidence.resolve_company_data_path(skill.storage_path, skill.tenant_id)
        assert written.is_relative_to(tmp_path)
        (written / "SKILL.md" if written.is_dir() else written).write_text(WORDS)
    elif stop == "held":
        (await db.scalars(select(SkillInstallation))).one().hold_state = "held"
    elif stop == "company":
        company = await db.get_one(Tenant, OWNER.tenant_id)
        rules = {"mode": "enforce", "execution_stopped": True}
        company.settings = {**company.settings, "skill_intake": rules}
    else:
        db.add(
            ResourcePolicy(
                tenant_id=OWNER.tenant_id,
                resource_key=f"skill:{skill_id}",
                resource_name="끔",
                enabled=False,
            )
        )
    await db.commit()
    assert await _may_read(db, reader, pins) == "denied"


@pytest.mark.parametrize("passes", [True, False])
async def test_what_a_skill_wrote_stays_while_a_change_to_the_skill_is_inspected(
    client: Any, db: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, passes: bool
) -> None:
    pins, reader, skill_id = await _inspected(client, db, tmp_path, monkeypatch)
    await _change(client, skill_id)
    assert await _may_read(db, reader, pins) == "allow"

    async def scan(root: Any, profile: Any) -> dict[str, Any]:
        report = await safe(root, profile)
        found = {"rule_id": "YR1", "severity": "critical", "file": "notes.md"}
        return report if passes else {**report, "findings": [*report["findings"], found]}

    monkeypatch.setattr(scanner, "scan", scan)
    await run_job()
    assert await _may_read(db, reader, pins) == ("allow" if passes else "denied")


async def test_what_a_skill_wrote_stays_when_its_inspection_is_out_of_date(
    client: Any, db: AsyncSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins, reader, _ = await _inspected(client, db, tmp_path, monkeypatch)
    monkeypatch.setattr(scanner, "fingerprint", lambda: "f" * 64)
    assert await _may_read(db, reader, pins) == "allow"
