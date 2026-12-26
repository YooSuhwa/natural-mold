from __future__ import annotations

import os
from dataclasses import asdict
from typing import Any
from unittest.mock import Mock, patch

import pytest

from app import config
from scripts import portless_dev as dev


def test_default_launch_isolates_runtime_and_shares_only_a_per_run_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MCP_GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("MCP_RUNTIME_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///synthetic.db")
    monkeypatch.setenv("MCP_RUNTIME_TOKEN_SECRET", "ignored-development-value")
    defaults = config._load_settings()  # noqa: SLF001
    assert defaults.mcp_gateway_enabled
    monkeypatch.setattr(config, "settings", defaults)
    session = dev.Session("local", gateway_port=4000)
    first = _launch(session)
    child = first["runtime"]
    assert child["MCP_RUNTIME_HOST"] == dev.HOST
    assert child["MCP_RUNTIME_PORT"] == "4400"
    assert "DATABASE_URL" not in child
    secret = child["MCP_RUNTIME_TOKEN_SECRET"]
    assert len(secret) >= 32 and secret != os.environ["MCP_RUNTIME_TOKEN_SECRET"]
    assert secret not in str(asdict(session))
    for name in ("api", "worker", "run"):
        assert first[name]["MCP_RUNTIME_URL"] == "http://127.0.0.1:4400"
        assert first[name]["MCP_RUNTIME_TOKEN_SECRET"] == secret
        assert first[name]["MCP_GATEWAY_ENABLED"] == "true"
    for name in ("frontend", "office"):
        assert "MCP_RUNTIME_TOKEN_SECRET" not in first[name]
    assert _launch(session)["runtime"]["MCP_RUNTIME_TOKEN_SECRET"] != secret


def _launch(session: dev.Session) -> dict[str, dict[str, str]]:
    started: dict[str, dict[str, str]] = {}

    def start(args: tuple[str, ...], **kwargs: Any) -> Mock:
        name = kwargs["cwd"].name
        if name == "backend":
            name = "api" if "uvicorn" in args else ("run" if "--types" in args else "worker")
        elif name == "mcp-runtime":
            assert args[1:] == ("-m", "moldy_mcp_runtime")
            name = "runtime"
        started[name] = kwargs["env"]
        return Mock()

    with (
        patch.dict(os.environ),
        patch.object(dev, "local_ports", return_value=(4200, 4300, 4400)),
        patch.object(dev.subprocess, "Popen", side_effect=start),
        patch.object(dev, "monitor", return_value=0),
        patch.object(dev, "stop_services"),
    ):
        assert dev.run_stack(session, lambda: False) == 0
    return started


@pytest.mark.parametrize("enabled", [True, False])
def test_explicit_remote_runtime_and_opt_out_are_preserved(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    url = "http://runtime.test" if enabled else ""
    monkeypatch.setenv("MCP_GATEWAY_ENABLED", str(enabled).lower())
    monkeypatch.setenv("MCP_RUNTIME_URL", url)
    monkeypatch.setattr(config, "settings", config._load_settings())  # noqa: SLF001
    result = _launch(dev.Session("local", gateway_port=4000))
    assert "runtime" not in result
    assert result["api"]["MCP_RUNTIME_URL"] == url
    assert result["run"]["MCP_GATEWAY_ENABLED"] == str(enabled).lower()


def test_stack_waits_for_runtime_to_be_healthy() -> None:
    session = dev.Session("local", gateway_port=4000)
    with (
        patch.object(dev, "responds", side_effect=lambda port, path: port != 4400) as health,
        patch.object(dev.Session, "public_ready", return_value=True),
        patch.object(dev.time, "sleep"),
    ):
        assert (
            dev.monitor(session, {}, 4200, 4300, Mock(side_effect=[False, True]), runtime_port=4400)
            == 0
        )
    health.assert_any_call(4400, "/healthz")
    assert session.phase == "starting"
