import os
import signal
import socket
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts import portless_dev as dev


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(dev, "STATE", tmp_path / "state")


def test_detached_worktrees_have_stable_distinct_names(tmp_path: Path) -> None:
    assert dev.worktree_prefix(tmp_path) is None
    first, second = tmp_path / "one", tmp_path / "two"
    for directory in (first, second):
        directory.mkdir()
        (directory / ".git").touch()

    with patch.object(dev.subprocess, "run") as git:
        git.return_value.stdout = "feature/office\n"
        assert dev.worktree_prefix(first) is None
        git.return_value.stdout = ""
        name = dev.worktree_prefix(first)
        assert name and name.startswith("wt-")
        assert dev.worktree_prefix(first) == name
        assert dev.worktree_prefix(second) != name


def test_plain_http_fails_before_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORTLESS_URL", "http://moldy.localhost")
    with pytest.raises(SystemExit, match="HTTPS"):
        dev.serve("test")


def serve_with_launcher() -> int:
    with dev.worktree_lock() as acquired:
        assert acquired
        dev.Session("test").publish("starting")
        return dev.serve("test")


def test_stack_uses_one_origin_and_stops_on_worker_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "mcp_gateway_enabled", False)
    from app.conversation_runs.site import RUN_JOBS

    url = "https://branch.moldy.localhost:8443"
    children: list[Mock] = []

    def launch(args: tuple[str, ...], **kwargs: object) -> Mock:
        child = Mock(pid=101 + len(children))
        child.poll.return_value = 7 if "--types" in args else None
        children.append(child)
        return child

    with (
        patch.dict(
            os.environ,
            PORTLESS_URL=url,
            PORT="4111",
            COOKIE_DOMAIN=".localhost",
            PROJECTS_ROOMS_OFFICE_ENABLED="false",
        ),
        patch.object(dev.signal, "signal"),
        patch.object(dev, "local_ports", return_value=(4200, 4300, 4400)),
        patch.object(dev.subprocess, "Popen", side_effect=launch) as spawn,
        patch.object(dev, "responds", side_effect=AssertionError("run worker must exit")),
        patch.object(dev.os, "killpg") as terminate,
    ):
        assert serve_with_launcher() == 7
        assert dev.current_session() is None
        assert os.environ["PROJECTS_ROOMS_OFFICE_ENABLED"] == "false"
        worker = (sys.executable, "-m", "app.jobs.worker")
        workers = [
            call.args[0] for call in spawn.call_args_list if "app.jobs.worker" in call.args[0]
        ]
        assert sorted(workers) == [worker, (*worker, "--types", ",".join(RUN_JOBS))]
        assert spawn.call_count == 5
        api = next(c.args[0] for c in spawn.call_args_list if "uvicorn" in c.args[0])
        timeout = int(api[api.index("--timeout-graceful-shutdown") + 1])
        assert 0 < timeout <= dev.RELOAD_GRACE // 2
        assert os.environ["COOKIE_DOMAIN"] == ""
        assert os.environ["COOKIE_SECURE"] == "true"
        assert os.environ["ACCOUNT_PUBLIC_ORIGIN"] == url
        assert os.environ["CORS_ALLOWED_ORIGINS"] == url
        assert os.environ["NEXT_PUBLIC_API_BASE_URL"] == "/"
        assert os.environ["MOLDY_WEB_ORIGIN"] == "http://127.0.0.1:4200"
        assert os.environ["MOLDY_API_ORIGIN"] == "http://127.0.0.1:4300"
        assert all(call.kwargs["start_new_session"] for call in spawn.call_args_list)
        for child in children:
            terminate.assert_any_call(child.pid, signal.SIGTERM)
            child.wait.assert_called()


def test_status_and_stop_follow_live_checkout_only(capsys: pytest.CaptureFixture[str]) -> None:
    session = dev.Session("old", "https://custom.moldy.localhost", 4155)
    with dev.worktree_lock() as acquired:
        assert acquired
        session.publish("ready")
        with patch.object(dev.Session, "public_ready", return_value=True):
            assert dev.control(stop=False) == 0
            output = capsys.readouterr().out
            assert session.origin in output and str(dev.ROOT) in output
        with patch.object(dev.Session, "public_ready", return_value=False):
            assert dev.control(stop=False) == 1
            assert "unhealthy" in capsys.readouterr().out
        replacement = dev.Session("new", session.origin, 4156)
        with patch.object(dev.time, "sleep", side_effect=lambda _: replacement.publish("starting")):
            assert dev.control(stop=True) == 0
        assert session.stop_requested()
        assert not replacement.stop_requested()
    assert dev.control(stop=False) == 1
    assert dev.control(stop=True) == 0
    assert not replacement.stop_requested()


def test_stop_waits_for_launcher_lock_and_ignores_stale_state(
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = dev.Session("first", "https://test.moldy.localhost", 4111)
    with dev.worktree_lock(session) as acquired:
        assert acquired
        assert dev.current_session(request_stop=True) == session
        assert dev.control(stop=False) == 1
        assert "stopping" in capsys.readouterr().out
        with (
            patch.object(dev.time, "monotonic", side_effect=[0, 36]),
            pytest.raises(SystemExit, match="did not stop"),
        ):
            dev.control(stop=True)
    assert dev.current_session() is None
    assert dev.control(stop=True) == 0
    with dev.worktree_lock(dev.Session("second")) as acquired:
        assert acquired
        assert not (dev.STATE / "stop").exists()


def test_launcher_reserves_checkout_before_portless_and_honors_early_stop() -> None:
    def during_launch(_cli: Path, args: list[str]) -> None:
        session = dev.current_session()
        assert session and session.phase == "starting"
        assert session.run_id in args
        with dev.worktree_lock() as acquired:
            assert not acquired
        (dev.STATE / "stop").write_text(session.run_id)
        with patch.object(dev, "run_stack") as start:
            assert dev.serve(session.run_id) == 0
            start.assert_not_called()
        raise SystemExit(0)

    with (
        patch.dict(
            os.environ,
            PORTLESS_PREFIX="test",
            PORTLESS_URL="https://test.moldy.localhost",
            PORT="4111",
        ),
        patch.object(dev.signal, "signal"),
        patch.object(Path, "is_file", return_value=True),
        patch.object(dev.os, "execv", side_effect=during_launch),
        pytest.raises(SystemExit) as exit_result,
    ):
        dev.launch_proxy()
    assert exit_result.value.code == 0
    assert dev.current_session() is None


def test_local_ports_exclude_gateway_and_detect_occupied_port() -> None:
    with socket.socket() as gateway:
        gateway.bind((dev.HOST, 0))
        gateway.listen()
        port = gateway.getsockname()[1]
        assert dev.port_in_use(port)
        with pytest.raises(OSError, match="Address already in use"):
            dev.local_ports(port)
    web, api, runtime = dev.local_ports(port)
    assert len({web, api, runtime, port}) == 4


@pytest.mark.parametrize("occupied", [False, True])
def test_only_busy_startup_port_triggers_retry(
    occupied: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "mcp_gateway_enabled", False)
    failed = Mock()
    failed.poll.return_value = 1
    with (
        patch.dict(os.environ, PORTLESS_URL="https://test.moldy.localhost", PORT="4111"),
        patch.object(dev.signal, "signal"),
        patch.object(
            dev, "local_ports", side_effect=[(4200, 4300, 4400), (4400, 4500, 4600)]
        ) as allocate,
        patch.object(dev.subprocess, "Popen", return_value=failed),
        patch.object(dev, "stop_services") as cleanup,
        patch.object(dev, "port_in_use", side_effect=lambda port: occupied and port == 4300),
    ):
        assert serve_with_launcher() == 1
        assert allocate.call_count == cleanup.call_count == (2 if occupied else 1)


def test_local_services_alone_do_not_mark_public_https_ready() -> None:
    session = dev.Session("test", "https://test.moldy.localhost", 4111)
    dev.STATE.mkdir()
    with (
        patch.object(dev, "responds", return_value=True),
        patch.object(dev.Session, "public_ready", return_value=False),
        patch.object(dev.time, "sleep"),
    ):
        assert dev.monitor(session, {}, 4200, 4300, Mock(side_effect=[False, True])) == 0
    assert session.phase == "starting"


@pytest.mark.parametrize("recovers", [False, True])
def test_monitor_allows_reload_but_stops_on_sustained_api_failure(recovers: bool) -> None:
    session = dev.Session("test", "https://test.moldy.localhost", 4111)
    dev.STATE.mkdir()
    watcher = Mock()
    watcher.poll.return_value = None
    phases: list[str] = []

    def stopping() -> bool:
        if not phases or phases[-1] != session.phase:
            phases.append(session.phase)
        return len(phases) == 4

    with (
        patch.object(dev.time, "monotonic", side_effect=[0, 1, 4, 4 + dev.RELOAD_GRACE]),
        patch.object(dev.time, "sleep"),
        patch.object(dev.Session, "public_ready", return_value=True),
        patch.object(dev, "responds", side_effect=[True, True, False, recovers]),
    ):
        if recovers:
            assert dev.monitor(session, {"API": watcher}, 4200, 4300, stopping) == 0
            assert phases == ["starting", "ready", "unhealthy", "ready"]
        else:
            with pytest.raises(SystemExit, match="did not recover"):
                dev.monitor(session, {"API": watcher}, 4200, 4300, stopping)
            assert phases == ["starting", "ready", "unhealthy"]
