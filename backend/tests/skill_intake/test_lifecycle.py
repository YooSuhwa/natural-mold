from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.organization import Tenant
from app.models.skill import Skill
from app.services.skill_builder_finalize import finalize_draft_session
from app.skills.intake import review, scanner, tools, workflow
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup
from tests.test_skill_builder_finalize import _make_create_session


async def test_review_is_not_install(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "goal_sandbox_enabled", False)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "enforce", "review_all": True}}
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    start = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    await run_job()
    url = ROOT + "/" + start.json()["id"]
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 409
    submit = await client.post(url + "/review-request", headers=KEY, json=proof)
    assert submit.status_code == 202, submit.text
    row = await db.get(ApprovalRequest, UUID(submit.json()["approval_request_id"]))
    decision = {"type": "approve", "decision_digest": proof["decision_digest"]}
    with pytest.raises(AppError):
        await review.decide(db, unit_context(TEST_USER_ID), row, [decision])
    from app.dependencies import CurrentUser
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    uid = uuid4()
    admin = await ensure_unit_scope(
        db, CurrentUser(id=uid, email="admin@example.test", name="admin")
    )
    await db.commit()

    from app.models.organization import TenantRoleGrant

    with pytest.raises(AppError):
        await review.decide(db, admin, row, [decision])
    db.add(TenantRoleGrant(user_id=uid, tenant_id=admin.tenant_id, role="admin"))
    await db.commit()
    assert await review.notify_new_reviewers(db) == 1
    assert await review.notify_new_reviewers(db) == 0
    with pytest.raises(AppError):
        await review.decide(db, admin, row, [{"type": "approve", "decision_digest": "x" * 64}])
    await review.decide(db, admin, row, [decision])
    with pytest.raises(AppError):
        await review.decide(db, admin, row, [decision])
    assert not await db.scalar(select(Skill))
    from app.models.notification import Notification

    notice = await db.scalar(
        select(Notification).filter_by(
            user_id=TEST_USER_ID, kind="approval.decided", target_id=row.id
        )
    )
    assert notice and notice.link == "/skills?intake=" + start.json()["id"]
    assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 201


async def test_builder_inspects_before_finalization(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    session = await _make_create_session(db)
    ctx = unit_context(TEST_USER_ID)
    result = await finalize_draft_session(db, session_id=session.id, context=ctx)
    assert result.get("state") == "inspecting", result
    assert not await db.scalar(select(Skill))
    await run_job()

    async def authorize(db):
        assert await db.get(Tenant, ctx.tenant_id)

    from app.agent_runtime.skill_builder.tools import build_skill_builder_tools

    def registered():
        return {
            tool.name
            for tool in build_skill_builder_tools(
                session_id=str(session.id),
                workspace_path=str(tmp_path),
                context=ctx,
                session_factory=TestSession,
                include_runtime_tools=True,
            )
        }

    names = {"inspect_skill_source", "install_inspected_skill", "unpack_attachment_to_draft"}
    assert names <= registered()
    inspect, writes = tools.build(ctx, TestSession, authorize, builder=session.id)
    assert (await inspect.ainvoke({"github_url": "https://github.com/test/memo"}))[
        "state"
    ] == "external_consent_required"
    with monkeypatch.context() as off:
        off.setattr(settings, "skill_intake_chat_enabled", False)
        assert not registered().intersection(names)
        assert (await inspect.ainvoke({"intake_id": result["intake_id"]})) == {"error": "stale"}
    from app.agent_runtime.assistant.assistant_agent import _assistant_write_interrupt_on

    assert _assistant_write_interrupt_on(writes)["install_inspected_skill"][
        "allowed_decisions"
    ] == ["approve", "reject"]
    view = await inspect.ainvoke({"intake_id": result["intake_id"]})
    assert view["state"] == "ready", view
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    answer = await writes[0].ainvoke(
        {"intake_id": result["intake_id"], "operation": "commit", **proof}
    )
    assert answer.get("state") == "committed", answer


async def test_legacy_returns_resume_and_gc(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    result = await client.post("/api/skills", headers=KEY, json=TEXT)
    assert result.status_code == 409 and "intake_id" in result.text, result.text
    await run_job()
    from app.models.skill_intake import SkillIntake

    row = await db.scalar(select(SkillIntake))
    row.expires_at = workflow.now()
    await db.commit()
    await workflow.purge(db)
    assert row.state == "expired"
    assert not workflow.stage(row).exists()


def test_osv_replacement_and_integrity(tmp_path):
    import hashlib
    import json

    from app.skills.intake import osv

    hashes = {}
    for name in osv.ECOSYSTEMS:
        raw = workflow.pack(
            [
                (
                    "item.json",
                    json.dumps(
                        {
                            "id": "synthetic",
                            "affected": [{"package": {"ecosystem": name, "name": "demo"}}],
                        }
                    ).encode(),
                )
            ]
        )
        hashes[name] = hashlib.sha256(raw).hexdigest()
        (tmp_path / name).mkdir()
        (tmp_path / name / "all.zip").write_bytes(raw)
    store = tmp_path / "store"
    active = osv.activate(tmp_path, store, workflow.now(), hashes)
    assert len(osv.version(store / "current")) == 64
    with pytest.raises(ValueError, match="checksum"):
        osv.activate(tmp_path, store, workflow.now(), {**hashes, "npm": "bad"})
    assert (store / "current").resolve() == active
    (active / "npm" / "all.zip").write_bytes(b"bad")
    assert osv.version(store / "current") == "missing"


@pytest.mark.parametrize("system_origin", [False, True])
async def test_schedule_and_resume(client, db, tmp_path, monkeypatch, system_origin):
    from app.database import tenant_session
    from app.skills.creation import TextSkillCreation
    from app.skills.intake import evidence, maintenance
    from tests.authz.unit_scope_fixture import create_test_text_skill

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    ctx = unit_context(TEST_USER_ID)
    skill = await create_test_text_skill(
        db,
        TextSkillCreation(
            name="memo", slug="memo", description="한글 메모", content=TEXT["content"], version="1"
        ),
        ctx,
    )
    skill.is_system = system_origin
    await db.commit()
    with pytest.raises(AppError):
        await evidence.verify(db, ctx, skill)

    def session_for(owner):
        assert owner == ctx
        return tenant_session(owner, maker=TestSession)

    assert await maintenance.backfill(db, session_for) == 1
    await run_job()
    await db.refresh(skill)
    if system_origin:
        # An owner copy with no platform version cannot inherit catalog trust.
        with pytest.raises(AppError):
            await evidence.verify(db, ctx, skill)
    else:
        assert await evidence.verify(db, ctx, skill)
    assert await maintenance.backfill(db, session_for) == 0


async def test_observe_preserves_legacy_and_does_not_hold(client, db, monkeypatch, tmp_path):
    from app.models.skill_intake import SkillInstallation, SkillIntake

    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "observe", "review_all": True}}
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    result = await client.post("/api/skills", headers=KEY, json=TEXT)
    assert result.status_code == 201, result.text
    await run_job()
    row = await db.scalar(select(SkillIntake))
    assert row.state == "ready" and str(row.target_id) == result.json()["id"]
    assert not await db.scalar(select(SkillInstallation))
    assert (await client.get(ROOT + "/" + str(row.id))).json()["allowed_actions"] == ["cancel"]


async def test_retry_retires_outdated_pending_review(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "enforce", "review_all": True}}
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    url = ROOT + "/" + (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()["id"]

    async def review_id():
        await run_job()
        view = (await client.get(url)).json()
        proof = {k: view[k] for k in ("report_digest", "decision_digest")}
        reply = await client.post(url + "/review-request", headers=KEY, json=proof)
        assert reply.status_code == 202, reply.text
        return UUID(reply.json()["approval_request_id"])

    first = await review_id()
    monkeypatch.setattr(scanner, "fingerprint", lambda: "c" * 64)
    assert (await client.post(url + "/retry", headers=KEY)).status_code == 202
    assert (await db.get(ApprovalRequest, first, populate_existing=True)).status == "expired"
    assert await review_id() != first


@pytest.mark.parametrize("approved", [False, True])
async def test_policy_change_requires_fresh_review(client, db, monkeypatch, tmp_path, approved):
    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    rules = {"mode": "enforce", "review_all": True}
    tenant.settings = {**tenant.settings, "skill_intake": rules}
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    url = ROOT + "/" + (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    reply = await client.post(url + "/review-request", headers=KEY, json=proof)
    first = UUID(reply.json()["approval_request_id"])
    if approved:
        from app.dependencies import CurrentUser
        from app.models.organization import TenantRoleGrant
        from tests.authz.unit_scope_fixture import ensure_unit_scope

        uid = uuid4()
        admin = await ensure_unit_scope(
            db, CurrentUser(id=uid, email="admin@example.test", name="admin")
        )
        db.add(TenantRoleGrant(user_id=uid, tenant_id=admin.tenant_id, role="admin"))
        await db.commit()
        await review.decide(
            db,
            admin,
            await db.get(ApprovalRequest, first),
            [{"type": "approve", "decision_digest": proof["decision_digest"]}],
        )
    before = (await client.get(url)).json()
    assert before["state"] == ("approved" if approved else "awaiting_review")
    tenant.settings = {**tenant.settings, "skill_intake": {**rules, "version": 2}}
    await db.commit()
    assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 409
    stale = (await client.get(url)).json()
    assert stale["state"] == "retry_required"
    assert stale["allowed_actions"] == ["retry", "cancel"]
    if approved:
        tenant.settings = {**tenant.settings, "skill_intake": {"mode": "enforce", "version": 3}}
        await db.commit()
        changed = (await client.get(url)).json()
        assert changed["state"] == "retry_required"
        current = {key: changed[key] for key in proof}
        assert (await client.post(url + "/commit", headers=KEY, json=current)).status_code == 409
        assert not await db.scalar(select(Skill))
        tenant.settings = {**tenant.settings, "skill_intake": {**rules, "version": 4}}
        await db.commit()
        stale = (await client.get(url)).json()
    assert (await client.get(ROOT, params={"state": before["state"]})).json() == []
    assert (await client.get(ROOT, params={"state": "retry_required"})).json() == [stale]
    assert (await client.post(url + "/retry", headers=KEY)).status_code == 202
    current = (await client.get(url)).json()
    assert current["expires_at"] == before["expires_at"]
    assert current["approval_request_id"] is None
    assert (await db.get(ApprovalRequest, first, populate_existing=True)).status == (
        "approved" if approved else "expired"
    )
    await run_job()
    fresh = (await client.get(url)).json()
    assert fresh["allowed_actions"] == ["review-request", "cancel"]
    updated = {k: fresh[k] for k in proof}
    reply = await client.post(url + "/review-request", headers=KEY, json=updated)
    assert reply.status_code == 202
    assert UUID(reply.json()["approval_request_id"]) != first


async def test_capabilities_follow_worker_and_rollout(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    rules = {"mode": "enforce", "evaluation_enabled": True}
    tenant.settings = {**tenant.settings, "skill_intake": rules}
    await db.commit()
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    monkeypatch.setattr(settings, "skill_evaluation_enabled", True)

    async def enabled():
        return (await client.get(ROOT + "/capabilities")).json()["evaluation_enabled"]

    assert await enabled()
    for key, value in (
        ("execution_contract_trials", {}),
        ("execution_contract_stopped", True),
        ("skill_evaluation_enabled", False),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(settings, key, value)
            assert not await enabled()
    for override in ({"stopped": True}, {"execution_stopped": True}, {"mode": "observe"}):
        tenant.settings = {**tenant.settings, "skill_intake": {**rules, **override}}
        await db.commit()
        assert not await enabled()
