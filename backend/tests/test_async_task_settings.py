"""The registered settings of background work, with their real defaults."""

from __future__ import annotations

from dataclasses import replace
from typing import cast

import pytest

from app.config import settings
from app.exceptions import AppError, ValidationError
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    ASYNC_MAX_CONCURRENT,
    ASYNC_USER_STARTED,
    CHAT_WORK_NOTIFICATIONS,
    CONVERSATION_MESSAGES,
    CONVERSATION_MESSAGES_RECEIVE,
    REGISTRY,
    Setting,
    Stored,
    check_storable,
    decide,
    numeric_limit,
)
from app.services.feature_settings_admin import _limits, _mine, _rows


@pytest.fixture(autouse=True)
def real_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore what the suite's shared fixture changed; switch the installation's stops on."""
    for key in (CHAT_WORK_NOTIFICATIONS, AGENTS_ASYNC_SUBAGENTS):
        monkeypatch.setitem(
            cast("dict[str, Setting]", REGISTRY),
            key,
            replace(REGISTRY[key], defaults={"personal": True, "company": False}),
        )
    for flag in (
        "inbox_agent_sources_enabled",
        "independent_chat_jobs_enabled",
        "chat_work_notifications_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)


def test_a_company_has_background_work_off_until_its_administrator_turns_it_on() -> None:
    company = Stored(kind="company")
    for key in (CHAT_WORK_NOTIFICATIONS, AGENTS_ASYNC_SUBAGENTS, CONVERSATION_MESSAGES):
        assert decide(key, company).value is False, key
        assert decide(key, Stored(kind="personal")).value is True, key

    # Background work is allowed by itself; the notice that work has ended is another choice.
    alone = Stored(kind="company", company={AGENTS_ASYNC_SUBAGENTS: True})
    assert decide(AGENTS_ASYNC_SUBAGENTS, alone).value is True
    assert decide(CHAT_WORK_NOTIFICATIONS, alone).value is False
    assert check_storable(AGENTS_ASYNC_SUBAGENTS, "company", True, Stored(kind="company")) is True
    with pytest.raises(ValidationError):
        # What does depend on it still says so.
        check_storable(
            AGENTS_ASYNC_SUBAGENTS, "organization", True, Stored(kind="company", company={})
        )
    both = Stored(
        kind="company", company={CHAT_WORK_NOTIFICATIONS: True, AGENTS_ASYNC_SUBAGENTS: True}
    )
    assert decide(AGENTS_ASYNC_SUBAGENTS, both).value is True
    assert decide(ASYNC_USER_STARTED, both).value is True
    # The organization can turn it off for itself, and its users lose it with it.
    narrowed = Stored(
        kind="company", company=both.company, organization={AGENTS_ASYNC_SUBAGENTS: False}
    )
    assert decide(AGENTS_ASYNC_SUBAGENTS, narrowed).blocked_by == "organization"
    assert decide(ASYNC_USER_STARTED, narrowed).value is False


def test_a_user_chooses_whether_other_conversations_may_send_requests() -> None:
    allowed = Stored(kind="company", company={CONVERSATION_MESSAGES: True})
    assert decide(CONVERSATION_MESSAGES_RECEIVE, allowed).value is False
    assert check_storable(CONVERSATION_MESSAGES_RECEIVE, "user", True, allowed) is True
    opted_in = Stored(
        kind="company", company=allowed.company, user={CONVERSATION_MESSAGES_RECEIVE: True}
    )
    assert decide(CONVERSATION_MESSAGES_RECEIVE, opted_in).value is True
    declined = Stored(
        kind="company", company=allowed.company, user={CONVERSATION_MESSAGES_RECEIVE: False}
    )
    assert decide(CONVERSATION_MESSAGES_RECEIVE, declined).blocked_by == "user"
    assert decide(CONVERSATION_MESSAGES_RECEIVE, Stored(kind="company")).value is False


def test_an_organization_can_lower_a_limit_its_company_set_and_not_raise_it() -> None:
    assert numeric_limit(ASYNC_MAX_CONCURRENT, Stored(kind="company")) == 3
    company = Stored(kind="company", company={ASYNC_MAX_CONCURRENT: "2"})
    assert numeric_limit(ASYNC_MAX_CONCURRENT, company) == 2
    lowered = Stored(
        kind="company", company=company.company, organization={ASYNC_MAX_CONCURRENT: "1"}
    )
    raised = Stored(
        kind="company", company=company.company, organization={ASYNC_MAX_CONCURRENT: "10"}
    )
    assert numeric_limit(ASYNC_MAX_CONCURRENT, lowered) == 1
    assert numeric_limit(ASYNC_MAX_CONCURRENT, raised) == 2
    for source, stored, cap in (
        ("company", raised, "2"),
        ("default", Stored(organization=raised.organization), "3"),
    ):
        state = decide(ASYNC_MAX_CONCURRENT, stored)
        mine = next(row for row in _mine(stored).settings if row.key == ASYNC_MAX_CONCURRENT)
        admin = next(
            row for row in _limits("organization", stored) if row.key == ASYNC_MAX_CONCURRENT
        )
        assert (
            (state.value, state.source)
            == (mine.value, mine.source)
            == (admin.value, admin.source)
            == (cap, source)
        )
        assert admin.stored == "10" and admin.stored not in admin.choices
        with pytest.raises(AppError) as exc:
            check_storable(ASYNC_MAX_CONCURRENT, "organization", "5", stored)
        assert (exc.value.status, exc.value.code) == (422, "limit_exceeds_parent")
    # A value outside the list was never stored.
    assert numeric_limit(ASYNC_MAX_CONCURRENT, Stored(company={ASYNC_MAX_CONCURRENT: "99"})) == 3


def test_the_admin_screens_list_switches_and_limits_apart() -> None:
    stored = Stored(kind="company", company={ASYNC_MAX_CONCURRENT: "2"})
    switches = {row.key for row in _rows("organization", stored)}
    limits = {row.key: row for row in _limits("organization", stored)}

    assert AGENTS_ASYNC_SUBAGENTS in switches and ASYNC_MAX_CONCURRENT not in switches
    row = limits[ASYNC_MAX_CONCURRENT]
    assert (row.value, row.stored, row.choices) == ("2", None, ("1", "2"))
    assert check_storable(ASYNC_MAX_CONCURRENT, "organization", "1", stored) == "1"
    with pytest.raises(ValidationError):
        check_storable(ASYNC_MAX_CONCURRENT, "organization", "4", stored)
