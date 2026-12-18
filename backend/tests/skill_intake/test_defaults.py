"""Effective defaults use a tenant with no saved intake policy."""

from unittest.mock import AsyncMock

import pytest

from app.config import Settings, settings
from app.exceptions import AppError
from app.models.organization import Tenant, TenantRoleGrant
from app.skills.intake import github, policy
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, override_get_current_user
from tests.skill_intake.test_workflow import ROOT


def isolated_settings() -> Settings:
    return Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize("personal", [False, True])
async def test_unconfigured_intake_and_explicit_stops(client, db, monkeypatch, personal):
    monkeypatch.setattr(Settings, "personal_docker", property(lambda self: personal))
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    monkeypatch.setattr(settings, "skill_inspector_image", "")
    monkeypatch.delenv("SKILL_EVALUATION_ENABLED", raising=False)
    monkeypatch.delenv("SKILL_INTAKE_CHAT_ENABLED", raising=False)
    default = isolated_settings()
    assert default.skill_evaluation_enabled and default.skill_intake_chat_enabled
    await ensure_unit_scope(db, await override_get_current_user())
    await db.commit()
    response = await client.get(ROOT + "/capabilities")
    assert response.status_code == 200
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert "skill_intake" not in tenant.settings
    caps = response.json()
    assert caps["mode"] == "enforce" and caps["evaluation_enabled"]
    assert set(caps["sources"]) == {
        "attachment",
        "text",
        "upload",
        "builder",
        "marketplace",
        "existing",
        "github",
    }
    assert caps["inspector_configured"] is False
    for field in ("SKILL_EVALUATION_ENABLED", "SKILL_INTAKE_CHAT_ENABLED"):
        monkeypatch.setenv(field, "false")
    disabled = isolated_settings()
    assert not disabled.skill_evaluation_enabled and not disabled.skill_intake_chat_enabled
    ctx = unit_context(TEST_USER_ID)
    for override in [
        {"mode": "off"},
        {"mode": "observe"},
        {"evaluation_enabled": False},
        {"stopped": True},
        {"execution_stopped": True},
    ]:
        tenant.settings = {**tenant.settings, "skill_intake": override}
        await db.commit()
        rules = await policy.current(db, TEST_TENANT_ID)
        assert not rules.can_evaluate(TEST_TENANT_ID, ctx.org_id)
        assert not (await client.get(ROOT + "/capabilities")).json()["evaluation_enabled"]


@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize("repositories", [[], ["trusted/team"]])
async def test_saved_partial_scope_and_admin_patch(client, db, monkeypatch, personal, repositories):
    monkeypatch.setattr(Settings, "personal_docker", property(lambda self: personal))
    fetch = AsyncMock(side_effect=AssertionError("not on the list"))
    monkeypatch.setattr(github, "fetch", fetch)
    await ensure_unit_scope(db, await override_get_current_user())
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    assert (await policy.current(db, TEST_TENANT_ID)).github_scope == "any_public"
    tenant.settings = {
        **tenant.settings,
        "skill_intake": {
            "mode": "off",
            "evaluation_enabled": False,
            "sources": ["github"],
            "stopped": True,
        },
    }
    db.add(TenantRoleGrant(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, role="admin"))
    await db.commit()
    path = f"/api/tenants/{TEST_TENANT_ID}/guardrails/skill-intake"
    current = await client.get(path)
    result = await client.put(
        path, headers={"If-Match": current.headers["etag"]}, json={"repositories": repositories}
    )
    assert result.status_code == 200, result.text
    rules = await policy.current(db, TEST_TENANT_ID)
    assert rules.github_scope == "listed" and rules.repositories == repositories
    assert (
        rules.mode == "off"
        and rules.stopped
        and not rules.evaluation_enabled
        and rules.sources == ["github"]
    )
    tenant.settings = {**tenant.settings, "skill_intake": {"repositories": repositories}}
    await db.commit()
    rules = await policy.current(db, TEST_TENANT_ID)
    assert rules.github_scope == "listed" and rules.accepts("github")
    with pytest.raises(AppError) as denied:
        await github.public(rules, "other/team")
    assert denied.value.code == "source_disabled"
    fetch.assert_not_called()
    assert policy.Policy.model_validate(rules.model_dump(mode="json")) == rules


async def test_worker_switch_does_not_consume_queued_work_on_start(monkeypatch):
    from app.services.skill_evaluation_worker import SkillEvaluationWorker
    from tests.conftest import TestSession

    worker = SkillEvaluationWorker()
    monkeypatch.setenv("SKILL_EVALUATION_ENABLED", "false")
    monkeypatch.setattr(
        settings, "skill_evaluation_enabled", isolated_settings().skill_evaluation_enabled
    )
    try:
        assert not await worker.start(TestSession, reconcile_stale=True)
        assert worker._task is None
        monkeypatch.delenv("SKILL_EVALUATION_ENABLED")
        monkeypatch.setattr(
            settings, "skill_evaluation_enabled", isolated_settings().skill_evaluation_enabled
        )
        assert await worker.start(TestSession)
        assert worker._task is not None
    finally:
        await worker.stop()


def test_local_inspector_pin(tmp_path, monkeypatch):
    import app.config as config

    monkeypatch.setattr(config, "__file__", str(tmp_path / "backend/app/config.py"))
    monkeypatch.delenv("SKILL_INSPECTOR_IMAGE", raising=False)
    monkeypatch.setenv("APP_ENV", "dev")
    pin = tmp_path / "docker/skill-inspector/local-image.id"
    pin.parent.mkdir(parents=True)
    assert not isolated_settings().skill_inspector_image
    pin.write_text("some-tag")
    assert not isolated_settings().skill_inspector_image
    digest = "sha256:" + "1" * 64
    pin.write_text(digest)
    assert isolated_settings().skill_inspector_image == digest
    monkeypatch.setenv("SKILL_INSPECTOR_IMAGE", "")
    assert not isolated_settings().skill_inspector_image


@pytest.mark.parametrize("kind", ["inspected", "saved", "draft"])
async def test_command_never_falls_back_to_host(tmp_path, monkeypatch, kind):
    from app.agent_runtime import skill_executor
    from app.config import settings
    from tests.test_skill_executor_sandbox_denials import _ctx

    ctx = _ctx(tmp_path, slug="isolated", execution_profile={"requires_sandbox": False})
    if kind == "inspected":
        ctx.descriptors["isolated"].inspection = {"decision_digest": "a" * 64}
    elif kind == "saved":
        ctx.recheck = AsyncMock()
    else:
        ctx.audit_kind = "skill_builder.draft_test"
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)

    async def host(*args, **kwargs):
        pytest.fail("host fallback")

    monkeypatch.setattr(skill_executor, "_run_on_host", host)
    result = await skill_executor._create_skill_execute_tool(ctx).ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/isolated/",
            "command": "python scripts/run.py",
        }
    )
    assert "sandbox" in result


@pytest.mark.parametrize("restriction", [{"mode": "off"}, {"stopped": True}, {"sources": []}])
async def test_queued_inspection_stops_and_can_be_retried(
    client, db, monkeypatch, tmp_path, restriction
):
    from app.skills.intake import scanner
    from tests.skill_intake.test_workflow import KEY, TEXT, run_job, safe

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    scan = AsyncMock(side_effect=safe)
    monkeypatch.setattr(scanner, "scan", scan)
    row = await client.post(ROOT + "/text", json=TEXT, headers=KEY)
    assert row.status_code == 202
    path = ROOT + "/" + row.json()["id"]
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    before = tenant.settings
    tenant.settings = {**before, "skill_intake": restriction}
    await db.commit()
    await run_job()
    scan.assert_not_awaited()
    view = (await client.get(path)).json()
    assert view["state"] == "retry_required" and view["allowed_actions"] == ["cancel"]
    assert (await client.post(path + "/retry", headers=KEY)).status_code == 409
    tenant.settings = before
    await db.commit()
    assert (await client.post(path + "/retry", headers=KEY)).status_code == 202
    await run_job()
    scan.assert_awaited_once()
    assert (await client.get(path)).json()["state"] == "ready"
