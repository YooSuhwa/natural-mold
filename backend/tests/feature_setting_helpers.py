"""Pin feature defaults in tests that exercise the enabled path."""

from dataclasses import replace
from typing import cast

import pytest

from app.config import settings
from app.feature_settings import CHAT_STEER, CHAT_WORK_NOTIFICATIONS, REGISTRY, Setting


def company_default_on(monkeypatch: pytest.MonkeyPatch, key: str = CHAT_STEER) -> None:
    set_company_default(monkeypatch, key, True)


def set_company_default(monkeypatch: pytest.MonkeyPatch, key: str, enabled: bool) -> None:
    setting = REGISTRY[key]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        key,
        replace(setting, defaults={**setting.defaults, "company": enabled}),
    )


def enable_company_work_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", True)
    company_default_on(monkeypatch, CHAT_WORK_NOTIFICATIONS)


@pytest.fixture
def steering_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable same-run delivery before the test's chat admission captures its settings."""
    company_default_on(monkeypatch)


def company_allows_independent_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """A company whose administrator allowed independent work and its notices.

    Installation stop flags are separate from the company choices.
    """
    from app.feature_settings import AGENTS_ASYNC_SUBAGENTS, CHAT_WORK_NOTIFICATIONS

    for key in (CHAT_WORK_NOTIFICATIONS, AGENTS_ASYNC_SUBAGENTS):
        company_default_on(monkeypatch, key)


def enable_child_instructions(monkeypatch: pytest.MonkeyPatch, enabled: bool = True) -> None:
    """F04 as a run of a company sees it: the emergency stop and the company's switch.

    Instructions to a running child live under ``agents.async_subagents``.
    """
    from app.feature_settings import AGENTS_ASYNC_SUBAGENTS

    monkeypatch.setattr(settings, "child_tasks_enabled", enabled)
    company_default_on(monkeypatch, AGENTS_ASYNC_SUBAGENTS)


@pytest.fixture
def legacy_child_history(monkeypatch: pytest.MonkeyPatch) -> None:
    enable_child_instructions(monkeypatch, False)


@pytest.fixture
def legacy_run_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise mocks of execute_agent_invoke/stream, which a frozen graph never calls."""
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
