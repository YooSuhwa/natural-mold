import os
import signal
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts import portless_dev as dev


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
        dev.serve()


def test_stack_uses_one_origin_and_stops_on_worker_exit() -> None:
    url = "https://branch.moldy.localhost:8443"
    children = [Mock(pid=pid) for pid in range(101, 106)]
    for child in children:
        child.poll.return_value = None
    children[1].poll.return_value = 7
    with (
        patch.dict(os.environ, PORTLESS_URL=url, PORT="4111", COOKIE_DOMAIN=".localhost"),
        patch.object(dev.signal, "signal"),
        patch.object(dev, "local_ports", return_value=(4200, 4300)),
        patch.object(dev.subprocess, "Popen", side_effect=children) as spawn,
        patch.object(dev.os, "killpg") as terminate,
    ):
        assert dev.serve() == 7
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
