"""Guard the isolated model boundary used by both browser journeys."""

import asyncio
import json
import zipfile

import pytest

from app.config import settings
from app.skills.intake.evaluation import validate_cases
from tests.skill_intake import evaluation_replay as replay


@pytest.fixture
def work(tmp_path, monkeypatch):
    root = tmp_path / ".verify-moldy/runs/one/.moldy-test-run.verify"
    root.mkdir(parents=True)
    monkeypatch.setenv("MOLDY_TEST_RUN_ROOT", str(root))
    monkeypatch.setenv("MOLDY_DISABLE_ENV_FILE", "true")
    monkeypatch.setattr(settings, "database_url", "postgresql://127.0.0.1/moldy_skill_evaluation")
    monkeypatch.setattr(settings, "data_root", str(root / "backend/data"))
    for name in (
        "e2e_seed_user_enabled",
        "e2e_scripted_model_enabled",
        "skill_evaluation_enabled",
        "skill_sandbox_enabled",
    ):
        monkeypatch.setattr(settings, name, True)
    return root


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("database_url", "postgresql://127.0.0.1/moldy"),
        ("data_root", "data"),
        ("app_env", "production"),
        ("e2e_scripted_model_enabled", False),
        ("skill_evaluation_enabled", False),
        ("skill_sandbox_enabled", False),
    ],
)
def test_fixture_requires_an_isolated_enabled_stack(work, monkeypatch, setting, value):
    assert replay.isolated_root() == work
    monkeypatch.setattr(settings, setting, value)
    with pytest.raises(RuntimeError, match="dedicated verify-moldy"):
        replay.isolated_root()


@pytest.mark.parametrize("english", [False, True])
def test_grade_marker_stays_in_evaluation_data(work, english):
    path = work / "sales-report.zip"
    replay.package(path, english=english)
    with zipfile.ZipFile(path) as archive:
        cases = json.loads(archive.read("evals/evals.json"))["evals"]
        validate_cases(cases, slug="sales-report")
        for name in archive.namelist():
            if not name.startswith("evals/"):
                assert replay.MARKER.encode() not in archive.read(name)
        for index in (2, 7):
            case = cases[index]
            assert replay.MARKER in case.pop("expected")
            assert replay.MARKER not in json.dumps(case)
            assert archive.read(case["files"][0]).startswith(b"month,sales\n")


async def test_wire_rejects_answer_leaks_and_missing_grader_input(work):
    headers = {"Authorization": "Bearer " + replay.KEY}
    url = "https://api.openai.com/v1/chat/completions"
    async with replay.local_client() as client:
        for model, content in [(replay.RUNNER, replay.MARKER), (replay.GRADER, "unmarked")]:
            request = {"model": model, "messages": [{"role": "user", "content": content}]}
            with pytest.raises(AssertionError, match="Only the grading model"):
                await client.post(url, headers=headers, json=request)
        request = {
            "model": replay.GRADER,
            "messages": [{"role": "user", "content": replay.MARKER + "-3 " + replay.SUCCESS}],
        }
        response = await client.post(url, headers=headers, json=request)
        assert json.loads(response.json()["choices"][0]["message"]["content"])["goal_met"] == 1
    log = (work / "model-calls.jsonl").read_text()
    assert replay.MARKER not in log and replay.KEY not in log and replay.SUCCESS not in log


async def test_reload_gate_keeps_the_real_reply_until_the_browser_resumes(work, monkeypatch):
    marker = work / "reload-pending"
    marker.touch()
    sent = asyncio.Event()
    original = replay.record

    def observe(directory, **fields):
        original(directory, **fields)
        sent.set()

    monkeypatch.setattr(replay, "record", observe)
    payload = {
        "model": replay.RUNNER,
        "tools": [{"function": {"name": "read_file"}}],
        "messages": [{"role": "user", "content": "Summarize month 3 in report.csv."}],
    }
    async with replay.local_client() as client, asyncio.timeout(30):
        response = asyncio.create_task(
            client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": "Bearer " + replay.KEY},
                json=payload,
            )
        )
        await sent.wait()
        try:
            assert not response.done()
        finally:
            marker.unlink()
        message = (await response).json()["choices"][0]["message"]
        function = message["tool_calls"][0]["function"]
        assert function["name"] == "read_file"
        assert json.loads(function["arguments"]) == {"file_path": "/inputs/sales-3.csv"}
