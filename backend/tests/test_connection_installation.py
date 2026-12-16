from pathlib import Path

import pytest

from app.config import _settings_from_env_file
from app.credentials import connection_requirements as requirements

FLAGS = (
    "TOOL_CONNECTION_CARD_ENABLED",
    "TOOL_CONNECTION_WAIT_ENABLED",
    "TOOL_CONNECTION_RUNTIME_ENABLED",
    "TOOL_MANIFEST_PROMPT_ENABLED",
)


@pytest.mark.parametrize("disabled", [None, *FLAGS])
def test_installation_switches(monkeypatch: pytest.MonkeyPatch, disabled: str | None) -> None:
    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    if disabled:
        monkeypatch.setenv(disabled, "false")
    configured = _settings_from_env_file(None)
    monkeypatch.setattr(requirements, "settings", configured)
    for name in FLAGS:
        assert getattr(configured, name.lower()) is (name != disabled)
    card = disabled != FLAGS[0]
    assert requirements.card_enabled() is card
    assert requirements.wait_enabled() is (card and disabled != FLAGS[1])
    assert requirements.runtime_enabled() is (card and disabled != FLAGS[2])
    assert configured.tool_manifest_prompt_enabled is (disabled != FLAGS[3])


def test_example_matches_installation_defaults() -> None:
    example = Path(__file__).resolve().parents[1] / ".env.example"
    lines = example.read_text().splitlines()
    for name in FLAGS:
        assert [line for line in lines if line.startswith(name + "=")] == [name + "=true"]
