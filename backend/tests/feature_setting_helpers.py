"""Tests that exercise a feature a company has off by default turn the default on."""

from dataclasses import replace
from typing import cast

import pytest

from app.feature_settings import CHAT_STEER, REGISTRY, Setting


def company_default_on(monkeypatch: pytest.MonkeyPatch, key: str = CHAT_STEER) -> None:
    setting = REGISTRY[key]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        key,
        replace(setting, defaults={"personal": True, "company": True}),
    )


@pytest.fixture
def steering_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable same-run delivery before the test's chat admission captures its settings."""
    company_default_on(monkeypatch)
