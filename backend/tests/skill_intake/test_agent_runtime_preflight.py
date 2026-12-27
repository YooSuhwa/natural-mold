import hashlib
import json
from dataclasses import replace

import httpx
import pytest

from app.agent_runtime import evaluation_sandbox_policy as sandbox
from app.agent_runtime import skill_executor, skill_sandbox
from app.config import settings
from app.exceptions import AppError
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.skills.intake import agent_plan, rule_grader
from tests.skill_intake.agent_plan_fixture import options
from tests.skill_intake.test_agent_caller import SECOND, SLOT, provider_reply
from tests.skill_intake.test_agent_caller import request as ask
from tests.skill_intake.test_agent_grade import GOOD
from tests.skill_intake.test_agent_materials import SCRIPT
from tests.skill_intake.test_agent_payments import PRICE, grade, hold, spent
from tests.skill_intake.test_agent_payments import funded as funded
from tests.test_skill_evaluation_sandbox import trial as trial


@pytest.mark.parametrize("effect", ["agent", "grade", "command"])
@pytest.mark.parametrize(
    "change", ["offline", "policy", "python", "node", "grader", "consent", "approval"]
)
async def test_runtime_change_after_grant_or_upload_stops_the_next_action(
    db, trial, funded, monkeypatch, effect, change
):
    caller = funded.caller
    assert (await ask(caller)).cost_usd == PRICE
    funded.requests.clear()
    funded.responses.append(provider_reply(json.dumps(GOOD)))
    changed = False

    def health(request):
        assert not db.in_transaction()
        assert request.url.path == "/health"
        if changed and change == "offline":
            return httpx.Response(503)
        status: dict = {"status": "healthy"}
        if not changed or change != "policy":
            status["evaluation"] = {
                "image_fingerprint": hashlib.sha256(
                    settings.skill_sandbox_image.encode()
                ).hexdigest(),
                "engines": [e for e in ("python", "node") if not changed or e != change],
            }
        return httpx.Response(200, json=status)

    async def grader():
        assert not db.in_transaction()
        if changed and change == "consent":
            run = await db.get_one(SkillEvaluationRun, funded.run_id)
            run.run_config = {**run.run_config, "command_consent": False}
            await db.commit()
        if changed and change == "approval":
            skill = await db.get_one(Skill, caller.context.skill_id)
            skill.approval_default = {"mode": "always"}
            await db.commit()
        return not changed or change != "grader"

    monkeypatch.setattr(
        skill_sandbox, "evaluation_sandbox_reason", sandbox.evaluation_sandbox_reason
    )
    monkeypatch.setattr(
        sandbox,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(health)),
    )
    monkeypatch.setattr(rule_grader, "grader_available", grader)
    send = caller._send

    async def after_grant(slot, grant, prepared):
        nonlocal changed
        assert grant.send and not db.in_transaction()
        changed = True
        return await send(slot, grant, prepared)

    async def authorize(argv):
        nonlocal changed
        changed = trial.uploaded
        await caller.authorize()

    if effect == "command":
        trial.run_id = caller.workspace.run_id
        trial.trial_id = caller.workspace.trial_id
        operation = skill_executor.execute_evaluation_command(
            replace(caller.context.runtime_context, audit_kind="skill_evaluation.agent"),
            caller.workspace,
            replace(trial.hooks, authorize=authorize),
            ["python", SCRIPT],
            audit_db=db,
        )
    else:
        monkeypatch.setattr(caller, "_send", after_grant)
        operation = grade(funded) if effect == "grade" else ask(caller, SECOND)

    with pytest.raises(AppError) as stopped:
        await operation
    assert stopped.value.code == "evaluation_changed"
    assert changed and not funded.requests and not db.in_transaction()
    if effect == "command":
        assert trial.uploaded and not trial.launched.is_set()
        assert trial.closed and not trial.pending
    assert caller.metrics()["cost_usd"] == PRICE
    assert await spent(db, funded.ctx) - funded.before == PRICE


async def test_missing_grader_prevents_claim_and_can_recover(db, funded, monkeypatch):
    async def unavailable():
        assert not db.in_transaction()
        return False

    with monkeypatch.context() as offline:
        offline.setattr(rule_grader, "grader_available", unavailable)
        with pytest.raises(AppError) as stopped:
            await ask(funded.caller)
        assert stopped.value.code == "evaluation_changed"
        assert not funded.requests
        assert (await hold(db, funded.run_id, SLOT)).state == "reserved"
        assert await spent(db, funded.ctx) == funded.before

    context = funded.caller.context
    skill = await db.get_one(Skill, context.skill_id)
    cases = await db.get_one(SkillEvaluationSet, context.evaluation_set_id)
    quote = await agent_plan.estimate(
        db, funded.ctx, skill, cases, options(**funded.plan["options"])
    )
    assert quote["cost"] == funded.plan["cost"]
