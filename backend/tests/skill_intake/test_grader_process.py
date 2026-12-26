from __future__ import annotations

import asyncio
import json
import shutil
import signal
import sys
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest

from app.http_ssl import get_outbound_ssl_context
from app.outbound.client import local_docker_image_available
from app.skills.intake import grader_child, grader_process
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.grader_process import GraderError, invoke
from app.skills.intake.rule_grader import grade_trial, grader_available, grader_configured


def _answer():
    record = AgentRecord("trial", "sales", "결과를 알려 줘")
    record.add_step("완료")
    return {
        "record": record,
        "case": {"expected": "완료"},
        "grade": {"goal_met": 1, "criteria": dict.fromkeys(CRITERIA, True)},
        "has_skill": True,
        "files": [],
    }


def _script(source: str) -> list[str]:
    return [sys.executable, "-I", "-S", "-B", "-c", source]


async def test_grader_self_check_needs_isolation_and_does_not_inherit_env(monkeypatch):
    monkeypatch.setenv("MOLDY_TEST_SYNTHETIC", "SYNTHETIC_CANARY")
    assert grader_configured() is True
    assert await grader_available() is True


@pytest.mark.parametrize("fault", ["modified", "rehashed", "extra", "symlink", "missing"])
async def test_grader_rejects_changes_before_loading_code(tmp_path, monkeypatch, fault):
    vendor = tmp_path / grader_child.VENDOR.name
    shutil.copytree(grader_child.VENDOR, vendor)
    monkeypatch.setattr(grader_child, "VENDOR", vendor)
    manifest = vendor / "SHA256SUMS"
    source = vendor / "skillevaluator" / "evidence.py"
    original = sha256(source.read_bytes()).hexdigest()
    if fault in {"modified", "rehashed"}:
        source.write_bytes(source.read_bytes() + b"\n")
        if fault == "rehashed":
            digest = sha256(source.read_bytes()).hexdigest()
            manifest.write_text(manifest.read_text().replace(original, digest))
    elif fault == "extra":
        (vendor / "extra.py").write_text("unused = True\n")
    elif fault == "symlink":
        duplicate = tmp_path / "copy.py"
        source.rename(duplicate)
        source.symlink_to(duplicate)
    else:
        source.unlink()

    async def unexpected(*args, **kwargs):
        pytest.fail("검증되지 않은 배포본으로 새 채점 프로세스를 열었습니다.")

    monkeypatch.setattr(grader_process, "_exchange", unexpected)
    assert grader_configured() is False
    assert await grader_available() is False
    result = await grade_trial(**_answer())
    assert result["status"] == "unmeasured"
    assert result["reason_code"] == "grader_error"
    assert result["scores"]["goal_met"] == 1
    assert result["record"] is None


async def test_no_host_fallback_while_the_mac_runtime_is_unavailable(monkeypatch):
    monkeypatch.setattr(grader_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(grader_process.shutil, "which", lambda _: None)
    assert grader_configured() is False
    assert await grader_available() is False


@pytest.mark.parametrize(
    "response",
    [
        b"",
        b"[]",
        b'{"scores":{}}',
        b'{"edits":[],"edits":[],"scores":{}}',
        b'{"scores":{"security":1,"security_passed":"yes"},"edits":[]}',
        b"not json",
    ],
)
async def test_bad_grader_response_cannot_satisfy_a_goal_only_case(monkeypatch, response):
    async def broken(*args):
        return response

    monkeypatch.setattr(grader_process, "_exchange", broken)
    result = await grade_trial(**_answer())
    assert result["passed"] is None
    assert result["reason_code"] == "grader_error"
    assert result["scores"]["goal_met"] == 1
    assert result["scores"]["security_passed"] is None
    assert result["record_status"] == "unavailable"


async def test_oversized_grader_output_never_reaches_json_decoder(monkeypatch):
    command = _script("import sys;sys.stdin.read();print(' ' * 262144 + '{}')")
    monkeypatch.setattr(grader_process, "_launch", lambda *_: command)
    with pytest.raises(GraderError):
        await invoke("score", {}, asyncio.get_running_loop().time() + 30)


@pytest.mark.real_deadlines
@pytest.mark.parametrize(
    ("mode", "stop"), [("score", "cancel"), ("score", "deadline"), ("regex", "deadline")]
)
async def test_kills_the_whole_process_group_on_deadline_or_cancellation(monkeypatch, mode, stop):
    child = "import signal; print('ready',flush=True); signal.pause()"
    command = _script(
        "import signal,subprocess,sys;"
        f"subprocess.Popen({json.dumps(_script(child))});"
        "signal.pause()"
    )
    launch = grader_process._launch

    def isolated(requested, name):
        return command if requested == mode else launch(requested, name)

    monkeypatch.setattr(grader_process, "_launch", isolated)
    real_start = asyncio.create_subprocess_exec
    real_deadline = asyncio.timeout_at
    started = asyncio.Event()
    processes = []
    deadlines = []

    async def start(*args, **kwargs):
        proc = await real_start(*args, **kwargs)
        if list(args) != command:
            return proc
        processes.append(proc)
        assert proc.stdout is not None
        assert await proc.stdout.readline() == b"ready\n"
        started.set()
        return proc

    def deadline(when):
        guard = real_deadline(when)
        deadlines.append(guard)
        return guard

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(asyncio, "timeout_at", deadline)
    data = _answer()
    if mode == "regex":
        data["case"]["checks"] = [
            {"type": "output_contains", "text": "완료"},
            {"type": "output_matches", "pattern": "완료"},
        ]
    task = asyncio.create_task(grade_trial(**data))
    await asyncio.wait_for(started.wait(), 30)
    if stop == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)
    else:
        deadlines[-1].reschedule(asyncio.get_running_loop().time())
        result = await asyncio.wait_for(task, 30)
        assert result["passed"] is None
        assert result["reason_code"] == "grader_error"
        assert result["scores"]["goal_met"] == 1
        if mode == "regex":
            assert result["scores"]["security_passed"] is True
            assert [row["passed"] for row in result["checks"]] == [True, None]
    assert processes[0].returncode == -signal.SIGKILL
    assert processes[0].stdout.at_eof()


async def test_only_fixed_entry_points_can_run():
    with pytest.raises(GraderError):
        await invoke("unlisted", {}, asyncio.get_running_loop().time() + 30)


async def test_parent_always_clears_env_for_process_launcher(monkeypatch):
    monkeypatch.setenv("MOLDY_TEST_SYNTHETIC", "SYNTHETIC_CANARY")
    command = _script(
        "import os,sys,json;sys.stdin.read();"
        "print(json.dumps({'clean':'MOLDY_TEST_SYNTHETIC' not in os.environ,"
        "'empty':not os.listdir('.')}))"
    )
    monkeypatch.setattr(grader_process, "_launch", lambda *_: command)
    result = await invoke("score", {}, asyncio.get_running_loop().time() + 30)
    assert result == {"clean": True, "empty": True}


@pytest.mark.parametrize(
    ("status", "configured"), [(200, True), (302, False), (404, False), (None, False)]
)
def test_mac_setup_reads_only_local_image_metadata(monkeypatch, status, configured):
    def unexpected(*args, **kwargs):
        pytest.fail("가용성을 조회할 때 프로세스를 실행했습니다.")

    def check(request):
        assert request.method == "GET"
        assert str(request.url) == f"http://localhost/images/{grader_process.IMAGE}/json"
        assert "authorization" not in request.headers
        assert not request.content
        if status is None:
            raise httpx.ConnectError("unavailable")
        return httpx.Response(status, headers={"location": "https://example.invalid"})

    def transport(*, uds, trust_env, verify):
        assert verify is get_outbound_ssl_context()
        assert uds == "/var/run/docker.sock"
        assert trust_env is False
        return httpx.MockTransport(check)

    monkeypatch.setattr(grader_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(grader_process.shutil, "which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(httpx, "HTTPTransport", transport)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected)
    assert grader_configured() is configured


def test_linux_setup_needs_seccomp_and_executable_and_no_process(monkeypatch, tmp_path):
    def unavailable(*args):
        raise OSError

    def unexpected(*args, **kwargs):
        pytest.fail("가용성을 조회할 때 프로세스를 실행했습니다.")

    linux = SimpleNamespace(platform="linux", executable=sys.executable)
    monkeypatch.setattr(grader_process, "sys", linux)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected)
    monkeypatch.setattr(grader_process.ctypes, "CDLL", unavailable)
    assert grader_configured() is False
    monkeypatch.setattr(
        grader_process.ctypes, "CDLL", lambda _: SimpleNamespace(seccomp_load=lambda: None)
    )
    assert grader_configured() is True
    linux.executable = str(tmp_path / "missing")
    assert grader_configured() is False


@pytest.mark.parametrize(
    "image", ["python", "python:latest", "python@sha256:1234", "a/b@sha256:" + "a" * 64]
)
def test_unpinned_or_nested_image_names_do_not_reach_the_local_engine(monkeypatch, image):
    def unexpected(*args, **kwargs):
        pytest.fail("고정된 이미지로 확인하기 전에 로컬 엔진 연결을 열었습니다.")

    monkeypatch.setattr(httpx, "HTTPTransport", unexpected)
    assert local_docker_image_available(image) is False
