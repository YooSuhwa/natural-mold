from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from app.authz.execution_access import Pins
from app.config import settings
from app.models.organization import OrganizationMember
from app.models.skill import Skill
from app.services.execution_contract.identity import digest
from app.skills.intake import scanner
from app.skills.intake.evidence import check_skill_access, verify
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.execution_contract.test_access import running
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup


@pytest.mark.parametrize("prepared", [False, True])
async def test_t04_d_evidence_with_live_s0_participant(client, db, tmp_path, monkeypatch, prepared):
    await setup(db, client, monkeypatch, tmp_path)
    ctx = unit_context(TEST_USER_ID)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    monkeypatch.setattr(scanner, "scan", safe)
    submission = (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()
    await run_job()
    url = ROOT + "/" + submission["id"]
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201
    key = UUID(result.json()["skill_id"])
    expected = await verify(db, ctx, await db.get(Skill, key), required=True)
    assert expected
    await db.commit()
    _, actor = await running(db, prepared=prepared)
    participant = actor.participant_id
    await db.commit()
    plan = digest(expected.plan())
    pins = Pins(ctx, plan_digest=plan, approved_digest=plan)
    tree = expected.execution_tree_hash

    async def check(action, evidence=expected, mounted=tree, pinned=pins):
        outcome = await check_skill_access(db, participant, action, pinned, key, evidence, mounted)
        await db.commit()
        return outcome.code

    assert await check("resume") == "allow"
    assert await check("read", mounted="0" * 64) == "stale"
    assert await check("send", replace(expected, inspection_id=uuid4())) == "stale"
    assert await check("connect", pinned=replace(pins, approved_digest="changed")) == "stale"
    member = await db.get(OrganizationMember, (ctx.org_id, ctx.user_id))
    assert member
    member.status = "removed"
    await db.commit()
    for action in ("read", "send", "model", "connect", "resume"):
        assert await check(action) in ("held", "denied")
