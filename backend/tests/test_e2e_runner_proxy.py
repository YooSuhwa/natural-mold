"""Partial-acquisition cleanup tests for the live egress proxy."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import e2e_runner_proxy as proxy_module
from e2e_runner_proxy import (
    ProxyProcess,
    ProxyStartError,
    private_live_values,
    read_proxy_receipt,
    start_live_proxy,
)
from postgres_manifest_io import RunnerInterrupted


class _Process:
    def poll(self) -> None:
        return None


def _inherited() -> dict[str, str]:
    return {
        "PATH": "",
        "HOME": "/tmp",
        "E2E_LLM_BASE_URL": "https://gateway.invalid/v1",
        "E2E_LLM_API_KEY": "upstream-key",
        "E2E_LLM_MODEL": "model",
    }


def test_proxy_sigint_reaps_partial_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = io.BytesIO()
    monkeypatch.setattr(
        proxy_module, "start_owned_process", lambda *_args, **_kwargs: (_Process(), log)
    )
    monkeypatch.setattr(proxy_module, "stop_process", lambda _process: False)
    monkeypatch.setattr(
        proxy_module.time, "sleep", lambda _seconds: (_ for _ in ()).throw(RunnerInterrupted(2))
    )

    with pytest.raises(ProxyStartError) as captured:
        start_live_proxy(SimpleNamespace(run_root=tmp_path), _inherited())  # type: ignore[arg-type]

    assert captured.value.signal_number == 2
    assert captured.value.process_group_stopped is False
    assert log.closed is True


def test_proxy_invalid_ready_reaps_partial_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "proxy-ready.json").write_text("not-json")
    log = io.BytesIO()
    monkeypatch.setattr(
        proxy_module, "start_owned_process", lambda *_args, **_kwargs: (_Process(), log)
    )
    monkeypatch.setattr(proxy_module, "stop_process", lambda _process: True)

    with pytest.raises(ProxyStartError, match="egress_proxy_not_ready") as captured:
        start_live_proxy(SimpleNamespace(run_root=tmp_path), _inherited())  # type: ignore[arg-type]

    assert captured.value.process_group_stopped is True
    assert log.closed is True


def test_proxy_forwards_only_the_call_limit_and_the_exact_owned_loopback_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given both live settings, when the proxy starts, then its child gets only these two."""
    captured_environment: dict[str, str] = {}
    log = io.BytesIO()

    def start_proxy_child(
        *_args: object, env: dict[str, str], **_kwargs: object
    ) -> tuple[_Process, io.BytesIO]:
        captured_environment.update(env)
        (tmp_path / "proxy-ready.json").write_text(
            '{"proxyBaseUrl":"http://127.0.0.1:43123/v1"}', encoding="utf-8"
        )
        return _Process(), log

    monkeypatch.setattr(proxy_module, "start_owned_process", start_proxy_child)
    inherited = {
        **_inherited(),
        "E2E_EGRESS_ALLOW_OWNED_LOOPBACK": "1",
        "E2E_LLM_MAX_CALLS": "250",
        "OPENAI_API_KEY": "unrelated-provider-secret",
        "E2E_LLM_MODEL_EXTRA": "unrelated-live-control",
    }

    proxy = start_live_proxy(SimpleNamespace(run_root=tmp_path), inherited)  # type: ignore[arg-type]

    assert captured_environment["E2E_EGRESS_ALLOW_OWNED_LOOPBACK"] == "1"
    assert captured_environment["E2E_LLM_MAX_CALLS"] == "250"
    assert "E2E_EGRESS_PORT" not in captured_environment
    assert "OPENAI_API_KEY" not in captured_environment
    assert "E2E_LLM_MODEL_EXTRA" not in captured_environment
    assert proxy.base_url == "http://127.0.0.1:43123/v1"


def _proxy(receipt: Path) -> ProxyProcess:
    return ProxyProcess(_Process(), io.BytesIO(), "http://127.0.0.1:43123/v1", "token", receipt)  # type: ignore[arg-type]


def test_the_result_of_a_live_run_has_every_call_and_leaves_out_the_model_address(
    tmp_path: Path,
) -> None:
    receipt = tmp_path / "proxy-receipt.json"
    call = {"method": "POST", "path_class": "chat_completions", "status": 200, "count": 1}
    records = [{**call, "origin": "https://gateway.invalid"}]
    receipt.write_text(json.dumps({"attempts": 3, "records": records}))

    result = read_proxy_receipt(_proxy(receipt), clean_stop=True)

    assert result == {"enabled": True, "clean_stop": True, "attempts": 3, "records": [call]}


@pytest.mark.parametrize(
    ("address", "hosts"),
    [("https://gateway.invalid:8443/v1", ("gateway.invalid",)), ("http://127.0.0.1:4000/v1", ())],
)
def test_the_address_and_keys_of_a_live_run_are_kept_out_of_its_files(
    tmp_path: Path, address: str, hosts: tuple[str, ...]
) -> None:
    inherited = {**_inherited(), "E2E_LLM_BASE_URL": address}

    values = private_live_values(_proxy(tmp_path / "receipt.json"), inherited)

    assert values == ("upstream-key", "token", *hosts)
