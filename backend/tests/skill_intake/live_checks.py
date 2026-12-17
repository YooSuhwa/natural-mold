"""Explicitly invoked local acceptance checks. Never scheduled by normal pytest discovery."""

import json
import os
import sys
from time import monotonic

import pytest

from app.agent_runtime import skill_sandbox
from app.config import settings
from app.skills.intake import github, scanner
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, setup


@pytest.fixture(autouse=True)
def real_services(monkeypatch):
    assert os.getenv("D_REAL_INTAKE") == "1"
    monkeypatch.setattr(settings, "skill_inspector_image", os.environ["D_SCAN_IMAGE"])
    monkeypatch.setattr(settings, "skill_osv_root", os.environ["D_OSV_ROOT"])
    assert scanner.osv_version() not in {"expired", "missing"}


@pytest.fixture
def local_server(monkeypatch, tmp_path):
    from tests.sqlite_test_engine import TestSession

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    host = os.environ["D_SB_LOCAL"]
    assert host.startswith("127.0.0.1:") and host[10:].isdigit()
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(settings, "skill_sandbox_domain", host)
    monkeypatch.setattr(settings, "skill_sandbox_api_key", os.environ["D_SB_KEY"])
    monkeypatch.setattr(settings, "skill_sandbox_use_server_proxy", True)
    monkeypatch.setattr(settings, "skill_sandbox_image", "python:3.12-slim")
    return host


async def test_local_sandbox(tmp_path, local_server):
    pkg = tmp_path / "skill"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(TEXT["content"])
    (pkg / "memo.py").write_text("""from pathlib import Path
import os
assert os.getuid()!=0
out=Path('/workspace/outputs')
assert not (out/'answer.txt').exists()
(out/'answer.txt').write_text('한글 확인')
print('completed')
""")
    for name in ("one", "two"):
        out = tmp_path / name
        res = await skill_sandbox.run_in_sandbox(
            [sys.executable, "memo.py"],
            skill_dir=pkg,
            output_dir=out,
            env={},
            timeout_seconds=15,
            domains=(),
        )
        print("sandbox", res)
        assert res.returncode == 0 and res.stdout.strip() == "completed"
        assert (out / "answer.txt").read_text() == "한글 확인"


@pytest.mark.parametrize("eco", ["PyPI", "npm"])
async def test_real_snapshot(tmp_path, eco):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(TEXT["content"])
    if eco == "PyPI":
        (pkg / "requirements.txt").write_text("requests==2.19.0\n")
    else:
        (pkg / "package.json").write_text(
            json.dumps({"name": "demo", "version": "1.0.0", "dependencies": {"lodash": "4.17.10"}})
        )
    start = monotonic()
    report = await scanner.scan(pkg, {})
    print(
        eco,
        round(monotonic() - start, 2),
        report["score"],
        report["missing_checks"],
        [r["rule_id"] for r in report["findings"]][:8],
    )
    assert report["complete"] and any(r["rule_id"] == "SC4" for r in report["findings"])


async def test_public_github(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(github.github_budget, "engine", db.bind)
    data = {
        "url": "https://github.com/anthropics/skills",
        "external_consent": True,
        "ref": "c82f95bc9d46711013adb11f692bcd915f559ce0",
    }
    r = await client.post(ROOT + "/github", headers=KEY, json=data)
    assert r.status_code == 202, r.text[:350]
    item = r.json()
    print(item["state"], item["source"], item["candidates"][:6])
    url = ROOT + "/" + item["id"]
    assert "skills/brand-guidelines" in item["candidates"]
    assert item["source"]["commit"] == "c82f95bc9d46711013adb11f692bcd915f559ce0"
    # Force a cache miss. The retry must download the same pinned archive.
    (cache,) = tmp_path.rglob("source.zip")
    cache.unlink()
    choice = {"commit": item["source"]["commit"], "path": "skills/brand-guidelines"}
    r = await client.post(url + "/select", headers=KEY, json=choice)
    assert r.status_code == 202, r.text[:350]
    await run_job()
    view = (await client.get(url)).json()
    print(view["state"], view.get("decision"), view["allowed_actions"])
    assert "commit" in view["allowed_actions"]
    result = await client.post(
        url + "/commit",
        headers=KEY,
        json={k: view[k] for k in ("report_digest", "decision_digest")},
    )
    assert result.status_code == 201, result.text[:350]
    assert result.json()["revision_id"]


@pytest.mark.parametrize("legacy_skill_policy", [False, True], indirect=True)
async def test_builder(db, local_server, legacy_skill_policy):
    from app.services import skill_draft_workspace as workspace
    from tests.test_skill_builder_consent import _make_session, _sandbox_tools

    session = await _make_session(db)
    root = workspace.resolve_workspace_dir(session.draft_workspace_path or "")
    (root / "scripts").mkdir()
    (root / "scripts" / "hello.py").write_text(
        "import os\nassert os.getuid()==1000\nprint('DRAFT_OK')\n"
    )
    tool = next(t for t in _sandbox_tools(session) if t.name == "test_skill_draft")
    result = await tool.ainvoke({"command": "python scripts/hello.py"})
    if legacy_skill_policy:
        assert "DRAFT_OK" in result, result
    else:
        assert result == "Error: test_approval_required"


@pytest.mark.parametrize("room", [True, False])
async def test_tool_isolation_and_recovery(tmp_path, local_server, monkeypatch, room):
    from tests.test_skill_sandbox import _invoke, _tool

    tool, output = _tool(tmp_path, room=room)
    script = tmp_path / "runtime/demo/scripts/run.py"
    script.write_text(
        "import os\nfrom pathlib import Path\nassert os.getuid()==1000\n"
        "assert Path('/workspace/outputs/earlier.txt').exists()=="
        + str(not room)
        + "\nprint('ISOLATED_OK')\n"
    )
    monkeypatch.setattr(settings, "skill_sandbox_domain", "127.0.0.1:1")
    assert await _invoke(tool) == "Error: skill sandbox is unavailable."
    monkeypatch.setattr(settings, "skill_sandbox_domain", local_server)
    result = await _invoke(tool)
    assert "ISOLATED_OK" in result, result
    assert (output / "earlier.txt").read_text() == "from an earlier turn"


@pytest.mark.parametrize("cancel", [True, False])
async def test_stop_real_run(tmp_path, local_server, monkeypatch, cancel):
    import asyncio

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(TEXT["content"])
    (pkg / "wait.py").write_text("from time import sleep\nsleep(12)\n")
    entered = asyncio.Event()
    original = skill_sandbox.run_command

    async def observed(*args, **kwargs):
        entered.set()
        return await original(*args, **kwargs)

    monkeypatch.setattr(skill_sandbox, "run_command", observed)
    task = asyncio.create_task(
        skill_sandbox.run_in_sandbox(
            [sys.executable, "wait.py"],
            skill_dir=pkg,
            output_dir=None,
            env={},
            timeout_seconds=20 if cancel else 2,
            domains=(),
        )
    )
    try:
        if cancel:
            await asyncio.wait_for(entered.wait(), timeout=75)
            await asyncio.sleep(1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result.timed_out and result.returncode is None, result
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
