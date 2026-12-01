"""Check the compiled frontend transport independently of the Playwright driver's mode."""

from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import run


def test_transport_overrides_for_build_start_and_driver(
    tmp_path: Path, monkeypatch: "pytest.MonkeyPatch"
) -> None:
    flag = "NEXT_PUBLIC_CHAT_RUNTIME"
    url = "http://localhost:3001"
    env = {flag: "inherited", "E2E_API_BASE_URL": "http://localhost:8001"}
    processes: dict[str, dict[str, str]] = {}

    def command(
        name: str,
        args: list[str],
        cwd: Path,
        cfg: dict[str, str],
        logs: Path,
        timeout: int = 300,
    ) -> None:
        processes[name] = dict(cfg)
        if args[2:4] == ["playwright", "test"]:
            Path(cfg["MOLDY_AGUI_PLAYWRIGHT_JSON"]).write_text("{}")

    def managed(
        name: str, args: list[str], cwd: Path, cfg: dict[str, str], logs: Path
    ) -> nullcontext[tuple[SimpleNamespace, Path]]:
        processes[name] = dict(cfg)
        return nullcontext((SimpleNamespace(pid=10), logs / name))

    reporter = Mock(return_value={"passed": True})
    monkeypatch.setattr(run, "command", command)
    monkeypatch.setattr(run, "managed", managed)
    monkeypatch.setattr(run, "wait_ready", Mock())
    monkeypatch.setattr(run, "playwright_report", reporter)
    record: dict = {"processes": {}, "browser": {}}
    with ExitStack() as stack:
        run.browser_gate(
            url,
            env,
            tmp_path,
            tmp_path,
            tmp_path,
            stack,
            [],
            [],
            [],
            tmp_path,
            record,
            Mock(),
        )

    for stage in ("build-ag_ui", "next-ag_ui"):
        assert flag not in processes[stage]
    assert record["frontend_transport_environment"] == {
        "build_and_start_override": None,
        "expected_browser_transport": "ag_ui",
    }
    groups = {"performance-ag_ui", "standard-reconnect"}
    assert {call.kwargs["group"] for call in reporter.call_args_list} == groups
    for group in groups:
        cfg = processes[group]
        assert flag not in cfg
        assert cfg["E2E_BASE_URL"] == url
        assert cfg["MOLDY_AGUI_PLAYWRIGHT_GROUP"] == group
        assert Path(cfg["MOLDY_AGUI_PLAYWRIGHT_JSON"]) == tmp_path / f"pw-{group}.json"
