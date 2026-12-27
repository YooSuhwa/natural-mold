from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import select

from app.agent_runtime import evaluation_sandbox_policy, skill_sandbox
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import AppError
from app.models.execution_contract import Reservation
from app.models.model import Model
from app.models.organization import Tenant
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.routers import skill_evaluations as router
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import agent_plan, rule_grader
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.skill_route_testkit import ME, _enforce
from tests.skill_intake.agent_admission import quoted_request, submit_agent
from tests.skill_intake.test_agent_evaluation_api import AGENT, _trial
from tests.skill_intake.test_agent_materials import BUNDLE, install
from tests.skill_intake.test_evaluation_routes import register

SPLIT = {"runner_model_id": "text_primary", "grader_model_id": "text_fallback"}


async def prepare(db, client, tmp_path, monkeypatch):
    async def sandbox(scripts):
        return None

    async def grader():
        return True

    monkeypatch.setattr(settings, "execution_contract_trials", None)
    ctx, skill, _ = await install(db, client, monkeypatch, tmp_path, BUNDLE)
    monkeypatch.setattr(skill_sandbox, "evaluation_sandbox_reason", sandbox)
    monkeypatch.setattr(evaluation_sandbox_policy, "evaluation_sandbox_enabled", lambda: True)
    monkeypatch.setattr(rule_grader, "grader_configured", lambda: True)
    monkeypatch.setattr(rule_grader, "grader_available", grader)
    await register(db)
    await register(
        db,
        role="text_fallback",
        name="example-grader",
        supports_tools=False,
        cost_in="0.000001",
        cost_out="0.000005",
    )
    root = f"/api/skills/{skill.id}/evaluations"
    cases: list[dict[str, str | None]] = [
        {"input": f"모의 과제 {i}", "expected": f"모의 정답 {i}"} for i in range(8)
    ]
    cases[0] = {"input": "지금 몇 시야?", "expected_skill": None}
    saved = await client.post(root, json={"name": "모의 평가", "evals": cases})
    assert saved.status_code == 201, saved.text
    return ctx, skill, f"{root}/{saved.json()['id']}"


@pytest.fixture
def worker(monkeypatch):
    worker = SkillEvaluationWorker(queue_max_size=1)
    monkeypatch.setattr(router, "skill_evaluation_worker", worker)
    return worker


@pytest.fixture
async def ready(db, client, tmp_path, monkeypatch, worker):
    return await prepare(db, client, tmp_path, monkeypatch)


async def test_agent_availability_is_advisory_and_requires_edit(
    client, ready, monkeypatch, test_app
):
    _, skill, path = ready
    availability = f"{path.rsplit('/', 1)[0]}/agent-availability"
    default = await client.get(availability)
    assert default.status_code == 200, default.text
    assert default.json()["available"] is True
    assert default.json()["grader_model_id"] == "text_primary"
    split = await client.get(availability, params=SPLIT)
    assert split.status_code == 200
    assert split.json() == {**SPLIT, "available": True, "reason_code": None}
    unsupported = await client.get(availability, params={"grader_model_id": "text_fallback"})
    assert unsupported.json()["available"] is False
    assert unsupported.json()["reason_code"] == "agent_tools_unsupported"
    assert (await client.get(availability, params={"runner_model_id": "other"})).status_code == 422
    obj = f"skill:{skill.id}"
    viewer = _enforce(("can_use", obj), ("can_view", obj))
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: viewer)
    denied = await client.get(availability)
    assert denied.status_code == 200
    assert denied.json()["available"] is False
    assert denied.json()["reason_code"] == "permission_required"
    for operation in ("estimate", "runs"):
        result = await client.post(f"{path}/{operation}", json=AGENT)
        assert result.status_code == 403
        assert result.json()["error"]["details"]["required"] == "can_edit"


async def test_agent_saved_options_and_quote_replay(db, client, ready, worker):
    _, _, path = ready
    rid, quote, submit = await submit_agent(client, path, options={**SPLIT, "case_indexes": [7, 2]})
    assert quote["case_count"] == 2 and quote["case_indexes"] == [2, 7]
    assert quote["max_trials"] == 4 and quote["max_model_calls"] == 48
    assert quote["maximum_usd"] == "7.29907200"
    assert quote["slot_models"] == {
        "agent": {"provider": "openai", "model_name": "example-runner"},
        "grade": {"provider": "openai", "model_name": "example-grader"},
    }
    assert "base_url" not in str(quote) and "credential" not in str(quote)
    run = await db.get(Run, rid)
    assert run.kind == "agent" and run.eval_schema_version == 2
    assert (run.runner_version, run.grader_prompt_version) == ("moldy-agent-1", "independent-5")
    assert run.runner_model == "example-runner" and run.estimate == quote
    config = run.run_config
    assert config["v"] == 2 and config["quote"]["kind"] == "agent"
    for key in ("paid_consent", "external_consent", "command_consent"):
        assert config[key] is True
    assert config["quote"]["options"]["case_indexes"] == [2, 7]
    assert "모의 정답" not in str(config) and "synthetic-" not in str(config)
    again = await client.post(f"{path}/runs", json={**submit, "case_indexes": [2, 7]})
    assert again.status_code == 201 and again.json()["id"] == str(rid)
    assert again.json()["repeats"] == 1 and again.json()["baseline_comparison"] is True
    assert again.json()["max_trials"] == 4 and again.json()["completed_trials"] == 0
    assert (await db.scalars(select(Run.id))).one() == rid
    assert worker.pop_next(kind="agent").run_id == rid
    assert worker.pop_next(kind="agent") is None and worker.pop_next() is None


def _error(response, code, status=409):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code, response.text


async def test_explicit_consents_are_required_even_for_replay(db, client, ready):
    _, _, path = ready
    quote, body = await quoted_request(client, path, AGENT)
    assert quote["maximum_usd"] == "7.64313600"
    for key in ("paid_consent", "external_consent", "command_consent"):
        missing = {k: v for k, v in body.items() if k != key}
        for request in (missing, {**body, key: False}):
            _error(await client.post(f"{path}/runs", json=request), "consent_required")
        for bad in (1, "true", None):
            _error(
                await client.post(f"{path}/runs", json={**body, key: bad}),
                "VALIDATION_ERROR",
                422,
            )
    assert await db.scalar(select(Run.id)) is None
    accepted = await client.post(f"{path}/runs", json=body)
    assert accepted.status_code == 201, accepted.text
    for key in ("paid_consent", "external_consent", "command_consent"):
        _error(await client.post(f"{path}/runs", json={**body, key: False}), "consent_required")
    assert (await db.scalars(select(Run.id))).one() == UUID(accepted.json()["id"])
    assert await db.scalar(select(Reservation.state)) is None


async def test_quote_is_bound_to_exact_terms_and_expires_at_fifteen_minutes(
    client, db, ready, monkeypatch
):
    _, _, path = ready
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    monkeypatch.setattr(agent_plan, "now", lambda: now)
    quote, body = await quoted_request(client, path, AGENT)
    expires = datetime.fromisoformat(quote["expires_at"])
    assert expires == now + timedelta(minutes=15)
    for change in (
        {"quote_id": "0" * 64},
        {"expires_at": (expires - timedelta(seconds=1)).isoformat()},
        {"budget_usd": str(Decimal(quote["maximum_usd"]).quantize(Decimal(".01")))},
        {"budget_usd": "7.64313601"},
        {"case_indexes": [2]},
        {"repeats": 2},
        {"baseline_comparison": False},
        SPLIT,
    ):
        _error(await client.post(f"{path}/runs", json={**body, **change}), "quote_changed")
    now = expires
    _error(await client.post(f"{path}/runs", json=body), "quote_expired")
    assert await db.scalar(select(Run.id)) is None
    assert await db.scalar(select(Reservation.state)) is None
    fresh, accepted = await quoted_request(client, path, AGENT)
    assert quote["quote_id"] != fresh["quote_id"]
    assert (await client.post(f"{path}/runs", json=accepted)).status_code == 201


@pytest.mark.parametrize("options", [{}, {"baseline_comparison": False}])
async def test_negative_only_selection_has_no_baseline_or_grade_slots(client, db, ready, options):
    _, _, path = ready
    rid, quote, _ = await submit_agent(
        client, path, options={"case_indexes": [0], "repeats": 3, **options}
    )
    assert quote["case_count"] == 1 and quote["max_trials"] == 3
    assert quote["max_model_calls"] == quote["model_call_count"] == 30
    assert quote["uses_baseline_comparison"] is False and "grade" not in quote["slot_models"]
    plan = (await db.get(Run, rid)).run_config["quote"]
    assert plan["options"]["baseline_comparison"] is options.get("baseline_comparison", True)
    assert {t["arm"] for t in plan["trials"]} == {"with_skill"}
    assert "grade" not in plan["slot_routes"]


async def test_disabled_or_invalid_company_setting_invalidates_old_agent_quote_only(
    db, client, ready, monkeypatch
):
    ctx, _, path = ready
    availability = f"{path.rsplit('/', 1)[0]}/agent-availability"
    _, request = await quoted_request(client, path, AGENT)
    _, answer = await quoted_request(client, path, {"version": 2})
    tenant = await db.get(Tenant, ctx.tenant_id)
    for policy in ({"enabled": False, "revision": 1}, {"enabled": "yes", "revision": 1}):
        tenant.settings = {**tenant.settings, "skill_agent_evaluation": policy}
        await db.commit()
        disabled = (await client.get(availability)).json()
        assert (
            disabled["available"] is False
            and disabled["reason_code"] == "agent_evaluation_disabled"
        )
        _error(await client.post(f"{path}/estimate", json=AGENT), "agent_evaluation_disabled")
        _error(await client.post(f"{path}/runs", json=request), "agent_evaluation_disabled")
    accepted_answer = await client.post(f"{path}/runs", json=answer)
    assert accepted_answer.status_code == 201, accepted_answer.text
    tenant.settings = {
        **tenant.settings,
        "skill_agent_evaluation": {"enabled": True, "revision": 2},
    }
    await db.commit()
    _error(await client.post(f"{path}/runs", json=request), "quote_changed")
    with monkeypatch.context() as off:
        off.setattr(settings, "skill_evaluation_enabled", False)
        assert (await client.get(availability)).json()["reason_code"] == "evaluation_disabled"
        for body in (answer, request):
            _error(await client.post(f"{path}/runs", json=body), "evaluation_disabled")
    await submit_agent(client, path)
    assert (await client.get(f"{path}/runs")).json()[0]["id"] == accepted_answer.json()["id"]


@pytest.mark.parametrize("standby", [False, True])
@pytest.mark.parametrize("first", ["answer", "agent"])
async def test_queue_rejects_new_jobs_only_in_the_full_lane(
    db, client, ready, worker, first, standby
):
    _, _, path = ready
    worker.standby = standby
    requests = {"answer": {"version": 2}, "agent": AGENT}
    second = "answer" if first == "agent" else "agent"
    for kind in (first, second):
        base = requests[kind]
        _, submission = await quoted_request(client, path, base)
        queued = await client.post(f"{path}/runs", json=submission)
        assert queued.status_code == 201, queued.text
        duplicate = await client.post(f"{path}/runs", json=submission)
        assert duplicate.status_code == 201 and duplicate.json()["id"] == queued.json()["id"]
        _, other = await quoted_request(client, path, {**base, "repeats": 2})
        _error(await client.post(f"{path}/runs", json=other), "SKILL_EVALUATION_QUEUE_FULL")
        if standby:
            assert worker.pop_next(kind=kind) is None
        else:
            item = worker.pop_next(kind=kind)
            assert item and item.run_id == UUID(queued.json()["id"])
        assert worker.pop_next(kind=kind) is None
        worker.reserve_slot(kind=kind)
        worker.release_slot(kind=kind)
    assert sorted(await db.scalars(select(Run.kind))) == ["agent", "answer"]
    assert await db.scalar(select(Reservation.state)) is None


@pytest.mark.parametrize("status", ["queued", "running", "grading"])
async def test_cancel_only_the_selected_job_and_close_unfinished_trials(
    client, db, ready, worker, status, monkeypatch
):
    _, _, path = ready
    worker.queue_max_size = 2
    first, _, submission = await submit_agent(client, path)
    second, _, _ = await submit_agent(client, path, options={"case_indexes": [7]})
    target = await db.get(Run, first)
    target.status = status
    if status != "queued":
        db.add(_trial(target, status="running", completed_at=None, passed=None))
        db.add(_trial(target, arm="without_skill"))
    await db.commit()
    endpoint = f"{path}/runs/{first}/cancel"
    result = await client.post(endpoint, json={"reason": "취소 사유 예시"})
    assert result.status_code == 200, result.text
    cancelled = result.json()
    assert cancelled["status"] == "cancelled" and cancelled["reason_code"] is None
    assert cancelled["cancellation_reason"] == "user_requested"
    assert cancelled["completed_at"] == cancelled["cancellation_requested_at"]
    assert "취소 사유 예시" not in result.text
    assert cancelled["unmeasured_trials"] == int(status != "queued")
    _error(await client.post(endpoint, json={}), "SKILL_EVALUATION_RUN_NOT_CANCELLABLE")
    replay = await client.post(f"{path}/runs", json=submission)
    assert replay.status_code == 201 and replay.json()["status"] == "cancelled"
    assert replay.json()["id"] == str(first)
    assert worker.pop_next(kind="agent").run_id == second
    assert worker.pop_next(kind="agent") is None
    await db.refresh(target)
    target.summary = {"reason_code": "cancelled", "case_count": 2, "measured": 1}
    await db.commit()
    jobs = (await client.get(f"{path}/runs?kind=agent")).json()
    closed = next(job for job in jobs if job["id"] == str(first))
    assert closed["reason_code"] is None and closed["cancellation_reason"] == "user_requested"
    assert closed["summary"]["reason_code"] == "cancelled" and closed["summary"]["case_count"] == 2
    assert {j["id"]: j["status"] for j in jobs} == {str(first): "cancelled", str(second): "queued"}
    if status != "queued":
        trials = {t.arm: t for t in await db.scalars(select(Trial).where(Trial.run_id == first))}
        assert trials["without_skill"].status == "completed"
        pending = trials["with_skill"]
        assert pending.status == "unmeasured" and pending.passed is None
        assert pending.reason_code == "cancelled"
        await db.refresh(target)
        assert pending.completed_at == target.completed_at
    retry_time = datetime.fromisoformat(submission["expires_at"]) - timedelta(minutes=12)
    monkeypatch.setattr(agent_plan, "now", lambda: retry_time)
    quote, renewed = await quoted_request(client, path, AGENT)
    assert quote["quote_id"] != submission["quote_id"]
    _error(
        await client.post(f"{path}/runs", json={**renewed, "command_consent": False}),
        "consent_required",
    )
    restarted = await client.post(f"{path}/runs", json=renewed)
    assert restarted.status_code == 201 and restarted.json()["id"] != str(first)
    assert restarted.json()["status"] == "queued"


async def test_agent_fails_closed_if_dependency_disappears_before_admission(
    db, client, ready, monkeypatch
):
    _, _, path = ready
    _, body = await quoted_request(client, path, AGENT)

    async def missing():
        return False

    for module, name, reason, unavailable in (
        (rule_grader, "grader_available", "grader_unavailable", missing),
        (
            evaluation_sandbox_policy,
            "evaluation_sandbox_enabled",
            "sandbox_unavailable",
            lambda: False,
        ),
    ):
        with monkeypatch.context() as disabled:
            disabled.setattr(module, name, unavailable)
            _error(await client.post(f"{path}/runs", json=body), reason)
            assert await db.scalar(select(Run.id)) is None
    new_run = await client.post(f"{path}/runs", json=body)
    assert new_run.status_code == 201, new_run.text


async def test_changed_runner_cost_and_permissions_are_rechecked_at_admission(
    client, ready, db, test_app, monkeypatch
):
    _, skill, path = ready
    fallback = await db.scalar(select(Model).filter_by(model_name="example-grader"))
    fallback.supports_function_calling = True
    await db.commit()
    _, body = await quoted_request(client, path, AGENT)
    _error(
        await client.post(f"{path}/runs", json={**body, "runner_model_id": "text_fallback"}),
        "quote_changed",
    )
    runner = await db.scalar(select(Model).filter_by(model_name="example-runner"))
    runner.cost_per_input_token = Decimal("0.000002")
    await db.commit()
    _error(await client.post(f"{path}/runs", json=body), "quote_changed")
    _, revised = await quoted_request(client, path, AGENT)
    obj = f"skill:{skill.id}"
    viewer = frozenset({(ME, "can_use", obj), (ME, "can_view", obj)})
    recording = RecordingClient(viewer | {(ME, "can_edit", obj)})
    authz = AuthzService(recording, mode="enforce")
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)

    async def revoke_during_probe():
        recording.allowed = viewer
        return True

    monkeypatch.setattr(rule_grader, "grader_available", revoke_during_probe)
    denied = await client.post(f"{path}/runs", json=revised)
    _error(denied, "permission_required", 403)
    assert denied.json()["error"]["details"]["required"] == "can_edit"
    assert await db.scalar(select(Run.id)) is None


@pytest.mark.parametrize(
    ("kind", "plan"), [("agent", {}), ("agent", {"kind": "answer"}), ("answer", {"kind": "agent"})]
)
async def test_persisted_kind_and_quote_must_agree(db, ready, kind, plan):
    ctx, skill, path = ready
    saved = await db.get(router.SkillEvaluationSet, UUID(path.rsplit("/", 1)[1]))
    with pytest.raises(AppError) as rejected:
        await router.skill_evaluation_service.create_run(
            db,
            user_id=ctx.user_id,
            skill=skill,
            evaluation_set=saved,
            kind=kind,
            run_config={"v": 2, "quote": plan},
        )
    assert rejected.value.code == "quote_changed" and rejected.value.status == 409
    assert await db.scalar(select(Run.id)) is None


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_queued_quote_expires_at_worker_start_without_reserving_or_sending(
    client, db, ready, worker, monkeypatch
):
    from app.models.execution_contract import Attempt
    from app.services import skill_evaluation_worker_state as worker_state
    from app.skills.intake import evidence

    _, _, path = ready
    instant = evidence.now()
    monkeypatch.setattr(agent_plan, "now", lambda: instant)
    monkeypatch.setattr(evidence, "now", lambda: instant)
    monkeypatch.setattr(worker_state, "_now", lambda: instant.replace(tzinfo=None))
    rid, quote, submission = await submit_agent(client, path)
    instant += timedelta(minutes=15)
    assert instant == datetime.fromisoformat(quote["expires_at"])
    item = worker.pop_next(kind="agent")
    assert item and item.run_id == rid
    await worker.run_once(db, rid, kind=item.kind)
    await db.commit()
    listing = await client.get(f"{path}/runs?kind=agent")
    assert listing.status_code == 200, listing.text
    closed = listing.json()[0]
    assert closed["id"] == str(rid) and closed["status"] == "failed", closed
    assert closed["reason_code"] == "quote_expired", closed
    assert closed["completed_trials"] == 0 and closed["unmeasured_trials"] == 0
    assert (await client.get(f"{path}/runs/{rid}/trials")).json() == []
    assert await db.scalar(select(Reservation.state)) is None
    assert await db.scalar(select(Attempt.attempt_id)) is None
    _error(await client.post(f"{path}/runs", json=submission), "quote_expired")
    assert worker.pop_next(kind="agent") is None


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_interruption_replay_reads_the_failed_run_and_retry_needs_fresh_consent(
    client, db, ready, worker, monkeypatch
):
    from app.skills.intake import agent_run

    async def interrupt_before_reservation(db, job):
        raise RuntimeError("synthetic task interruption")

    _, _, path = ready
    instant = agent_plan.now()
    monkeypatch.setattr(agent_plan, "now", lambda: instant)
    first, _, submission = await submit_agent(client, path)
    item = worker.pop_next(kind="agent")
    assert item and item.run_id == first
    with monkeypatch.context() as barrier:
        barrier.setattr(agent_run, "_prepare", interrupt_before_reservation)
        await worker.run_once(db, first, kind=item.kind)
    await db.commit()
    replay = await client.post(f"{path}/runs", json=submission)
    assert replay.status_code == 201, replay.text
    assert replay.json()["status"] == "failed" and replay.json()["id"] == str(first)
    assert replay.json()["reason_code"] == "evaluation_interrupted"
    assert worker.pop_next(kind="agent") is None
    instant += timedelta(minutes=1)
    quote, renewed = await quoted_request(client, path, AGENT)
    assert quote["quote_id"] != submission["quote_id"]
    _error(
        await client.post(f"{path}/runs", json={**renewed, "command_consent": False}),
        "consent_required",
    )
    assert worker.pop_next(kind="agent") is None
    retried = await client.post(f"{path}/runs", json=renewed)
    assert retried.status_code == 201, retried.text
    fresh = UUID(retried.json()["id"])
    assert fresh != first and retried.json()["status"] == "queued"
    assert worker.pop_next(kind="agent").run_id == fresh
    assert dict((await db.execute(select(Run.id, Run.status))).all()) == {
        first: "failed",
        fresh: "queued",
    }
    assert await db.scalar(select(Reservation.state)) is None
