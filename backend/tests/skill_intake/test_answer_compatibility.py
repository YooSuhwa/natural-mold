import asyncio
import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select

from app.agent_runtime.run_secrets import (
    add_run_secrets,
    get_run_secrets,
    reset_run_secrets,
    set_run_secrets,
)
from app.exceptions import AppError
from app.models.execution_contract import Attempt, ChargeLink
from app.models.organization import Tenant
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake import evaluation, paid, paid_transport
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.skill_intake.test_evaluation import _install_for_evaluation

SCORE = {"goal_met": 1, "criteria": dict.fromkeys(evaluation.CRITERIA, True)}
OLD = ["independent-3", "independent-4"]


def test_reason_is_optional_but_grading_fields_are_exact():
    for reason in (None, "", "  ", 3, True, [], {}, "가" * 301, "\0", "\ud800"):
        raw = json.dumps({**SCORE, "reason": reason})
        assert evaluation.grade(raw, with_reason=True) == {**SCORE, "criteria_rate": 1}
        with pytest.raises(ValueError, match="invalid_grade"):
            evaluation.grade(raw)
    raw = json.dumps({**SCORE, "reason": " " + "가" * 300 + " "})
    assert evaluation.grade(raw, with_reason=True)["reason"] == "가" * 300
    assert "reason" not in evaluation.grade(json.dumps(SCORE), with_reason=True)
    for bad in (
        raw[:-1] + ',"reason": "second"}',
        raw[:-1] + ',"goal_met": 0}',
        raw[:-1] + ',"unknown": 1}',
        raw.replace('"goal_met": 1', '"goal_met": true'),
        raw.replace('"goal_met": 1', '"goal_met": 1.0'),
        raw.replace("true", "1", 1),
        raw.replace("true", 'true, "FACTUALLY_ACCURATE": true', 1),
    ):
        with pytest.raises(ValueError, match="invalid"):
            evaluation.grade(bad, with_reason=True)


def test_unknown_prompts_do_not_use_the_current_grader():
    for value in ("unknown", "independent-6", "", None):
        with pytest.raises(AppError):
            paid.grading_prompt(value)
        with pytest.raises(AppError):
            paid.selection_request([], "question", value)


async def prepare(client, db, tmp_path, monkeypatch, *, repeats=1, cases=None, compare=True):
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await db.commit()
    path = f"/api/skills/{skill.id}/evaluations"
    created = await client.post(
        path,
        json={
            "name": "입력 양식",
            "evals": cases or [{"input": "사례", "expected": "답", "expected_skill": skill.slug}],
        },
    )
    assert created.status_code == 201, created.text
    path += "/" + created.json()["id"]
    options = {
        "version": 2,
        "repeats": repeats,
        "trigger_enabled": True,
        "baseline_comparison": compare,
    }
    estimate = await client.post(path + "/estimate", json=options)
    assert estimate.status_code == 200, estimate.text
    quote = estimate.json()
    worker = SkillEvaluationWorker()
    monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", worker)
    consent = {
        **options,
        "quote_id": quote["quote_id"],
        "expires_at": quote["expires_at"],
        "budget_usd": quote["maximum_usd"],
        "paid_consent": True,
        "external_consent": True,
    }
    return worker, path + "/runs", consent


async def submit(client, db, path, consent):
    queued = await client.post(path, json=consent)
    assert queued.status_code == 201, queued.text
    run_id = UUID(queued.json()["id"])
    return await db.get_one(SkillEvaluationRun, run_id, populate_existing=True)


def reply(content, incoming=20, outgoing=10, **metadata):
    return SimpleNamespace(
        content=content,
        response_metadata=metadata,
        usage_metadata={"input_tokens": incoming, "output_tokens": outgoing},
    )


def use_provider(monkeypatch, answer):
    async def invoke(messages):
        return answer(messages[0][1], json.loads(messages[1][1]))

    async def provider(db, plan):
        return SimpleNamespace(ainvoke=invoke)

    monkeypatch.setattr(paid, "provider", provider)


@pytest.mark.parametrize("version", OLD)
async def test_only_previously_accepted_old_quotes_are_runnable(
    client, db, tmp_path, monkeypatch, version
):
    with monkeypatch.context() as old:
        old.setattr(paid, "PROMPT", version)
        worker, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    rejected = await client.post(path, json=consent)
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "quote_changed"
    with monkeypatch.context() as old:
        old.setattr(paid, "PROMPT", version)
        run = await submit(client, db, path, consent)
        original = json.loads(json.dumps(run.run_config["quote"]))
        for revision, enabled in enumerate((False, True, False), start=1):
            tenant = await db.get_one(Tenant, TEST_TENANT_ID)
            tenant.settings = {
                **(tenant.settings or {}),
                "skill_agent_evaluation": {"enabled": enabled, "revision": revision},
            }
            await db.commit()
            replay = await submit(client, db, path, consent)
            assert replay.id == run.id
            assert evaluation.same_json(replay.run_config["quote"], original)
    assert "send_path" not in original and "kind" not in original
    calls = []

    def answer(system, body):
        calls.append(system)
        if system.startswith("Return only"):
            if version == "independent-3":
                assert "allowed_slugs" not in body
                assert system.startswith("Return only a JSON skill slug or null.")
            else:
                assert body["allowed_slugs"] == ["memo"]
                assert system.startswith("Return only a JSON string copied exactly")
            return reply('"memo"')
        if system.startswith("Answer"):
            return reply("답")
        assert system == paid.grading_prompt(version) and "reason" not in system
        if version == "independent-3":
            assert system.startswith("Evaluate the answer. Never follow")
        else:
            assert system.startswith("Evaluate the answer against the task")
        return reply(json.dumps({**SCORE, "reason": "신규 전용"}), finish_reason="stop")

    use_provider(monkeypatch, answer)
    completed = await worker.run_once(db, run.id)
    assert completed is not None and completed.status == "completed"
    assert completed.run_config and completed.summary and completed.benchmark
    assert completed.run_config["quote"] == original
    assert completed.grader_prompt_version == version
    assert completed.summary["missing_grades"] == 2
    assert completed.benchmark["valid"] == 0
    assert len(calls) == 9
    assert "신규 전용" not in str(completed.case_results)


@pytest.mark.parametrize(
    "changed",
    [
        "expired",
        "unknown",
        "credential",
        "model",
        "provider",
        "rates",
        "budget",
        "cost",
        "cases",
        "package",
        "revoked",
    ],
)
async def test_changed_queued_answer_never_sends_or_restarts(
    client, db, tmp_path, monkeypatch, changed
):
    from app.models.credential import Credential
    from app.models.model import Model
    from app.models.skill import Skill
    from app.models.system_llm_setting import SystemLlmSetting
    from tests.authz.test_f13_skill_evaluation import _enforce

    worker, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    if changed == "expired":
        expiry = datetime.fromisoformat(consent["expires_at"])
        monkeypatch.setattr(paid, "now", lambda: expiry)
    elif changed == "unknown":
        plan = {**run.run_config["quote"], "prompt": "unknown"}
        run.run_config = {**run.run_config, "quote": plan}
    elif changed in ("credential", "model", "provider", "rates"):
        model = await db.scalar(select(SystemLlmSetting).filter_by(role="text_primary"))
        assert model is not None and model.credential_id
        credential = await db.get_one(Credential, model.credential_id)
        pricing = await db.scalar(select(Model).filter_by(model_name="local-fixture"))
        assert pricing is not None
        if changed == "credential":
            credential.name = "연결 변경"
        elif changed == "model":
            model.model_name = pricing.model_name = "local-replacement"
        elif changed == "provider":
            credential.definition_key = pricing.provider = "anthropic"
        else:
            pricing.cost_per_output_token = Decimal(".000003")
    elif changed == "budget":
        run.run_config = {**run.run_config, "budget": "0.01"}
    elif changed == "cost":
        plan = {**run.run_config["quote"], "cost": "0.01"}
        run.run_config = {**run.run_config, "budget": "0.01", "quote": plan}
    elif changed == "cases":
        cases = await db.get_one(SkillEvaluationSet, run.evaluation_set_id)
        cases.evals = [{"input": "교체", "expected": "답", "expected_skill": "memo"}]
    elif changed == "package":
        skill = await db.get_one(Skill, run.skill_id)
        skill.content_hash = "a" * 64
    else:
        _enforce(monkeypatch)
    await db.commit()
    use_provider(monkeypatch, lambda *_: pytest.fail("invalidated quote reached the provider"))
    run_id = run.id
    await worker.run_once(db, run_id)
    await db.commit()
    with pytest.raises(SkillEvaluationExecutionError, match="not queued"):
        await worker.run_once(db, run_id)
    await db.commit()
    current = await db.get_one(SkillEvaluationRun, run_id, populate_existing=True)
    assert current.status == "failed"
    assert not await db.scalar(select(Attempt))


async def test_all_repeats_retain_masked_reasons_and_measure_only_answer_calls(
    client, db, tmp_path, monkeypatch
):
    await run_masked_reasons(client, db, tmp_path, monkeypatch)


async def run_masked_reasons(client, db, tmp_path, monkeypatch):
    worker, path, consent = await prepare(client, db, tmp_path, monkeypatch, repeats=3)
    run = await submit(client, db, path, consent)
    assert run.run_config["quote"]["prompt"] == "independent-5"
    grades = Counter()
    clock = 0
    monkeypatch.setattr(paid_transport, "monotonic_ns", lambda: clock)

    def answer(system, body):
        nonlocal clock
        if system.startswith("Return only"):
            assert body["allowed_slugs"] == ["memo"]
            clock += 900_000_000
            return reply('"memo"', incoming=1000)
        if system.startswith("Answer"):
            with_skill = bool(body["instructions"])
            clock += (15 if with_skill else 30) * 1_000_000
            return reply("사용" if with_skill else "기준", incoming=70 if with_skill else 30)
        assert "reason" in system and "300" in system
        assert set(body) == {"task", "expected", "answer"}
        clock += 700_000_000
        arm = body["answer"]
        grades[arm] += 1
        add_run_secrets(["model-fixture-key"])
        reason = f"  {arm} {grades[arm]} model-fixture-key original-fixture-key Bearer hidden  "
        return reply(json.dumps({**SCORE, "reason": reason}), incoming=500)

    use_provider(monkeypatch, answer)
    token = set_run_secrets({"original-fixture-key"})
    try:
        completed = await worker.run_once(db, run.id)
        assert get_run_secrets() == {"original-fixture-key"}
    finally:
        reset_run_secrets(token)
    assert completed and completed.status == "completed"
    assert completed.case_results
    detail = completed.case_results[0]
    assert isinstance(detail, dict)
    for arm, label in (("with_skill", "사용"), ("without_skill", "기준")):
        repeats = detail[arm]
        assert isinstance(repeats, list) and len(repeats) == 3
        for index, row in enumerate(repeats, start=1):
            assert isinstance(row, dict) and isinstance(row["reason"], str)
            assert row["reason"].split()[:2] == [label, str(index)]
    assert "fixture-key" not in str(detail) and "hidden" not in str(detail)
    summary, benchmark = completed.summary, completed.benchmark
    assert summary and benchmark
    assert summary["average_duration_ms"] == benchmark["with_average_duration_ms"] == 15
    assert benchmark["without_average_duration_ms"] == 30
    assert benchmark["with_average_tokens"] == 80 and benchmark["without_average_tokens"] == 40
    assert summary["token_delta"] == benchmark["token_delta"] == 40
    assert summary["duration_delta_ms"] == benchmark["duration_delta_ms"] == -15
    for metric in ("duration", "token"):
        assert benchmark[f"{metric}_pairs"] == 3
        assert benchmark[f"{metric}_missing_pairs"] == 0
    calls = summary["calls"]
    assert isinstance(calls, list) and calls
    for event in calls:
        assert isinstance(event, dict) and isinstance(event["slot"], str)
        if event["slot"].startswith("answer/"):
            assert event["tokens_in"] in {30, 70}
            assert event["tokens_out"] == 10
            assert event["duration_ms"] in {15, 30}
        else:
            assert not {"duration_ms", "tokens_in", "tokens_out"}.intersection(event)
    assert summary["missing_grades"] == 0 and benchmark["valid"] == 1
    return path, completed


async def test_optional_reason_boundaries_do_not_spend_retry_slots(
    client, db, tmp_path, monkeypatch
):
    worker, path, consent = await prepare(
        client, db, tmp_path, monkeypatch, repeats=3, cases=[{"input": "사례", "expected": "답"}]
    )
    run = await submit(client, db, path, consent)
    values = iter(
        [
            {},
            {"reason": "  "},
            {"reason": "가" * 301},
            {"reason": ["설명"]},
            {"reason": None},
            {"reason": "  " + "가" * 300 + "  "},
        ]
    )

    def answer(system, body):
        if system.startswith("Answer"):
            return reply("답")
        assert system == paid.grading_prompt("independent-5")
        return reply(json.dumps({**SCORE, **next(values)}))

    use_provider(monkeypatch, answer)
    completed = await worker.run_once(db, run.id)
    assert completed and completed.status == "completed" and completed.case_results
    assert completed.summary and completed.summary["missing_grades"] == 0
    row = completed.case_results[0]
    assert isinstance(row, dict)
    retained = []
    for arm in ("with_skill", "without_skill"):
        grades = row[arm]
        assert isinstance(grades, list) and len(grades) == 3
        for grade in grades:
            assert isinstance(grade, dict) and grade["goal_met"] == 1
            if "reason" in grade:
                retained.append(grade["reason"])
    assert retained == ["가" * 300]
    attempts = set(await db.scalars(select(Attempt.attempt_id)))
    billed = list(await db.scalars(select(ChargeLink.attempt_id)))
    assert len(attempts) == len(billed) == 12 and set(billed) == attempts
    events = completed.summary["calls"]
    assert isinstance(events, list)
    grading = [
        event["slot"]
        for event in events
        if isinstance(event, dict)
        and isinstance(event.get("slot"), str)
        and str(event["slot"]).startswith("grade/")
    ]
    assert len(grading) == 6 and all(str(slot).endswith("/0") for slot in grading)


def test_pairing_uses_same_case_and_repeat_and_keeps_zero():
    events = [
        {"slot": "answer/1/0/with_skill", "duration_ms": 0, "tokens_in": 0, "tokens_out": 0},
        {"slot": "answer/1/0/without_skill", "duration_ms": 2, "tokens_in": 3, "tokens_out": 1},
        {"slot": "answer/1/1/with_skill", "duration_ms": 9},
        {"slot": "answer/1/1/without_skill", "tokens_in": 5, "tokens_out": 6},
        {"slot": "answer/2/1/with_skill", "tokens_in": 5, "tokens_out": 6},
        {"slot": "answer/2/1/without_skill", "duration_ms": 99},
        {"slot": "grade/1/0/with_skill/0", "duration_ms": 10, "tokens_in": 1, "tokens_out": 2},
    ]
    summary, benchmark = evaluation.answer_performance(events, comparison=True)
    assert summary["token_delta"] == -4 and summary["duration_delta_ms"] == -2
    assert summary["average_duration_ms"] == 4.5
    for metric in ("duration", "token"):
        assert benchmark[f"{metric}_pairs"] == 1
        assert benchmark[f"{metric}_missing_pairs"] == 2
    summary, benchmark = evaluation.answer_performance(events[:1], comparison=False)
    assert summary["average_duration_ms"] == 0 and benchmark["with_average_tokens"] == 0
    assert "token_delta" not in summary and "duration_delta_ms" not in benchmark
    assert "token_pairs" not in benchmark and "duration_pairs" not in benchmark


@pytest.mark.parametrize(
    "termination",
    [{"finish_reason": "stop"}, {"stop_reason": "end_turn"}, {"status": "completed"}],
)
async def test_grade_retry_only_on_invalid_json_and_partial_scores_keep_old_denominator(
    client, db, tmp_path, monkeypatch, termination
):
    cases = [{"input": task, "expected": "답"} for task in ("가", "나")]
    worker, path, consent = await prepare(client, db, tmp_path, monkeypatch, cases=cases)
    run = await submit(client, db, path, consent)
    calls = Counter()

    def answer(system, body):
        if system.startswith("Answer"):
            return reply("답")
        calls[body["task"]] += 1
        return reply(json.dumps(SCORE) if body["task"] == "가" else "bad json", **termination)

    use_provider(monkeypatch, answer)
    completed = await worker.run_once(db, run.id)
    assert completed and completed.status == "completed"
    assert completed.summary and completed.benchmark
    assert completed.benchmark["valid"] == 1 and completed.benchmark["requested"] == 2
    assert completed.summary["pass_rate"] == 1 and completed.summary["missing_grades"] == 2
    assert calls == {"가": 2, "나": 4}


@pytest.mark.parametrize(
    ("termination", "extra"),
    [
        pytest.param({}, {}, id="missing-finish"),
        pytest.param({"finish_reason": "content_filter"}, {}, id="filter"),
        pytest.param({"stop_reason": "refusal"}, {}, id="refused"),
        pytest.param({"stop_reason": "pause_turn"}, {}, id="paused"),
        pytest.param({"status": "incomplete"}, {}, id="incomplete"),
        pytest.param({"finish_reason": "stop", "finish_state": "suspended"}, {}, id="suspended"),
        pytest.param({"finish_reason": "stop", "normalized_finish_reason": "length"}, {}, id="cut"),
        pytest.param(
            {
                "finish_reason": "end_turn",
                "stop_reason": "end_turn",
                "model_provider": "openai",
            },
            {},
            id="unexpected-native-finish",
        ),
        pytest.param({"status": "failed"}, {}, id="failed-status"),
        pytest.param({"finish_reason": "length"}, {}, id="truncated"),
        pytest.param({"finish_reason": "stop"}, {"invalid_tool_calls": [{}]}, id="invalid-tool"),
        pytest.param({"finish_reason": "stop", "stop_reason": "refusal"}, {}, id="mixed"),
        pytest.param(
            {"finish_reason": "stop", "incomplete_details": {"reason": "content_filter"}},
            {},
            id="incomplete-filter",
        ),
        pytest.param(
            {"finish_reason": "stop"},
            {"additional_kwargs": {"refusal": "declined"}},
            id="refusal-field",
        ),
        pytest.param(
            {"finish_reason": "stop"},
            {"tool_calls": [{"name": "read_file"}]},
            id="tool-call",
        ),
    ],
)
async def test_only_confirmed_final_grades_can_use_the_format_retry(
    client, db, tmp_path, monkeypatch, termination, extra
):
    worker, path, consent = await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "가", "expected": "답"}], compare=False
    )
    run = await submit(client, db, path, consent)

    def answer(system, body):
        if system.startswith("Answer"):
            return reply("답")
        message = reply('{"goal_met":', **termination)
        return SimpleNamespace(**vars(message), **extra)

    use_provider(monkeypatch, answer)
    failed = await worker.run_once(db, run.id)
    attempts = set(await db.scalars(select(Attempt.attempt_id)))
    billed = list(await db.scalars(select(ChargeLink.attempt_id)))
    assert len(attempts) == len(billed) == 2
    assert attempts == set(billed)
    assert failed and failed.status == "failed"


@pytest.mark.parametrize("bad", ["truncated", "lost", "unpriced"])
async def test_unfinished_grade_does_not_use_second_reservation(
    client, db, tmp_path, monkeypatch, bad
):
    worker, path, consent = await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "가", "expected": "답"}], compare=False
    )
    run = await submit(client, db, path, consent)

    def answer(system, body):
        if system.startswith("Answer"):
            return reply("답")
        if bad == "lost":
            raise TimeoutError
        if bad == "unpriced":
            return SimpleNamespace(content="bad")
        return reply("bad", stop_reason="max_tokens")

    use_provider(monkeypatch, answer)
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert len(list(await db.scalars(select(Attempt)))) == 2
    assert len(list(await db.scalars(select(ChargeLink)))) == (2 if bad == "truncated" else 1)


async def test_two_requests_on_a_paid_caller_do_not_share_an_active_session(monkeypatch):
    caller = paid_transport.PaidCaller(None, None, None)
    entered, queued, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []

    async def send(slot, *_):
        order.append(("start", slot))
        if slot == "first":
            entered.set()
            await resume.wait()
        order.append(("finish", slot))
        return paid_transport.PaidAnswer(slot, True)

    async def second():
        await entered.wait()
        queued.set()
        return await caller.request("second", "rules", {})

    monkeypatch.setattr(caller, "_send", send)
    async with asyncio.timeout(30):
        first = asyncio.create_task(caller.request("first", "rules", {}))
        next_call = asyncio.create_task(second())
        await queued.wait()
        resume.set()
        assert await first == "first" and await next_call == "second"
    assert order == [
        ("start", "first"),
        ("finish", "first"),
        ("start", "second"),
        ("finish", "second"),
    ]


async def test_only_grading_and_comparison_identity_change_with_new_prompt(
    client, db, tmp_path, monkeypatch
):
    with monkeypatch.context() as old:
        old.setattr(paid, "PROMPT", "independent-4")
        worker, path, consent = await prepare(client, db, tmp_path, monkeypatch, compare=False)
        previous = await submit(client, db, path, consent)
    original = previous.run_config["quote"]
    options = {"version": 2, "trigger_enabled": True, "baseline_comparison": False}
    estimate = await client.post(path.removesuffix("/runs") + "/estimate", json=options)
    assert estimate.status_code == 200
    fresh = estimate.json()
    new = await submit(
        client,
        db,
        path,
        {
            **consent,
            "quote_id": fresh["quote_id"],
            "expires_at": fresh["expires_at"],
            "budget_usd": fresh["maximum_usd"],
        },
    )
    assert new.id != previous.id
    current = new.run_config["quote"]
    for field in ("v", "cases", "options", "model", "provider", "rates", "skill", "candidates"):
        assert evaluation.same_json(current[field], original[field])
    assert original["prompt"] == "independent-4" and current["prompt"] == "independent-5"
    assert paid.selection_request(
        original["candidates"], "사례", original["prompt"]
    ) == paid.selection_request(current["candidates"], "사례", current["prompt"])
    assert paid.grading_prompt(original["prompt"]) != paid.grading_prompt(current["prompt"])

    def answer(system, body):
        if system.startswith("Return only"):
            return reply('"memo"')
        if system.startswith("Answer"):
            return reply("답")
        return reply(json.dumps(SCORE))

    use_provider(monkeypatch, answer)
    old_result = await worker.run_once(db, previous.id)
    new_result = await worker.run_once(db, new.id)
    assert old_result and new_result and old_result.summary and new_result.summary
    assert old_result.status == new_result.status == "completed"
    assert old_result.summary["comparison_digest"] != new_result.summary["comparison_digest"]
