import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text

from app.authz.runtime import get_authz
from app.database import tenant_session
from app.migrations.org_authz_v1.rls_policies import disable_sql
from app.models.skill_evaluation import SkillEvaluationSet
from app.skills.intake import evaluation_trials
from tests.authz.skill_route_testkit import _enforce
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.skill_intake.evaluation_scope import assert_foreign_actors_cannot_access_evaluation
from tests.skill_intake.test_agent_evaluation_api import NOW, PRIVATE, _run, _trial


@pytest.mark.parametrize("rls", [True, False])
async def test_concurrent_set_revisions_preserve_owner_trial_access(
    lane, test_app, monkeypatch, rls
):
    if not rls:
        async with TestSession.begin() as db:
            quote = db.get_bind().dialect.identifier_preparer.quote
            for stmt in disable_sql(
                quote,
                (
                    "skills",
                    "skill_evaluation_sets",
                    "skill_evaluation_runs",
                    "skill_evaluation_trials",
                    "skill_evaluation_case_feedbacks",
                ),
            ):
                await db.execute(text(stmt))
    async with lane.sessions() as db:
        enabled = await db.scalar(
            text(
                "SELECT relrowsecurity FROM pg_class "
                "WHERE oid = 'skill_evaluation_trials'::regclass"
            )
        )
        assert enabled is rls
    monkeypatch.setattr(evaluation_trials, "utc_now_naive", lambda: NOW)
    client = lane.client
    body = {"name": "원본", "evals": [{"input": f"모의 과제 {i}"} for i in range(8)]}
    created = await client.post(lane.root, json=body)
    assert created.status_code == 201, created.text
    original = created.json()["id"]
    path = f"{lane.root}/{original}"
    async with tenant_session(unit_context(TEST_USER_ID), maker=lane.sessions) as db:
        saved = await db.get(SkillEvaluationSet, UUID(original))
        assert saved is not None
        agent = await _run(db, saved)
        other = await _run(db, saved)
        trial = _trial(agent)
        db.add(trial)
        await db.commit()
        obj = f"skill:{saved.skill_id}"

    revisions = await asyncio.gather(
        *(
            client.put(path, headers={"If-Match": f'"{original}"'}, json={**body, "name": name})
            for name in ("편집본 A", "편집본 B")
        )
    )
    accepted, rejected = sorted(revisions, key=lambda r: r.status_code)
    assert accepted.status_code == 201, accepted.text
    assert rejected.status_code == 412, rejected.text
    successor = accepted.json()["id"]
    assert rejected.json()["error"]["details"] == {"latest": successor}
    assert (await client.get(path)).json()["latest_visible_id"] == successor
    runs = f"{path}/runs"
    trials = f"{runs}/{agent.id}/trials"
    detail = f"{trials}/{trial.id}"
    feedback = f"{runs}/{agent.id}/case-feedback"
    opinion = {"case_index": 7, "verdict": "agree"}
    viewer = _enforce(("can_use", obj), ("can_view", obj))
    with monkeypatch.context() as view:
        view.setitem(test_app.dependency_overrides, get_authz, lambda: viewer)
        summary = await client.get(trials)
        assert summary.status_code == 200 and PRIVATE not in summary.text
        assert summary.json()[0]["id"] == str(trial.id)
        for denied in (
            await client.get(detail),
            await client.post(f"{runs}/{agent.id}/cancel", json={}),
            await client.put(feedback, json=opinion),
            await client.delete(f"{feedback}/7"),
        ):
            assert denied.status_code == 403, denied.text
            assert denied.json()["error"]["code"] == "permission_required"
            assert denied.json()["error"]["details"]["required"] == "can_edit"
            assert PRIVATE not in denied.text
    for endpoint, code in (
        (detail.replace(original, successor), "SKILL_EVALUATION_RUN_NOT_FOUND"),
        (f"{runs}/{other.id}/trials/{trial.id}", "SKILL_EVALUATION_TRIAL_NOT_FOUND"),
    ):
        missing = await client.get(endpoint)
        assert missing.status_code == 404, missing.text
        assert missing.json()["error"]["code"] == code
        assert "no-store" in missing.headers["cache-control"]
        assert PRIVATE not in missing.text
    await assert_foreign_actors_cannot_access_evaluation(
        client,
        test_app,
        monkeypatch,
        path=path,
        current=f"{lane.root}/{successor}",
        run_id=agent.id,
        trial_id=trial.id,
        sessions=lane.sessions,
    )
    result = await client.get(detail)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    assert result.json()["grade"]["reason"] == PRIVATE
    assert (await client.put(feedback, json=opinion)).status_code == 200
    assert (await client.get(feedback)).json()[0]["case_index"] == 7
    assert (await client.delete(f"{feedback}/7")).status_code == 204
