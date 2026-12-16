"""One function decides what a setting is worth and which layer said so."""

from __future__ import annotations

import pytest

from app.config import settings
from app.exceptions import ValidationError
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    CHAT_GOALS,
    CHAT_PAST_CONVERSATIONS,
    CHAT_RUNNING_ENTER,
    CHAT_STEER,
    CHAT_WORK_NOTIFICATIONS,
    CHAT_WORKSPACE,
    CONVERSATION_MESSAGES,
    CONVERSATION_MESSAGES_RECEIVE,
    PROJECTS_ROOMS,
    REGISTRY,
    ROOM_OFFICE,
    Setting,
    Stored,
    check_storable,
    decide,
    stored_values,
)

PERSONAL = {"kind": "personal"}


def test_rooms_respect_the_company_ceiling_and_personal_default() -> None:
    assert decide(PROJECTS_ROOMS, stored_values(PERSONAL)).value is True
    assert decide(PROJECTS_ROOMS, stored_values({})).value is True
    enabled = {"features": {PROJECTS_ROOMS: True}}
    disabled = {"features": {PROJECTS_ROOMS: False}}
    assert decide(PROJECTS_ROOMS, stored_values(enabled)).value is True
    assert decide(PROJECTS_ROOMS, stored_values(enabled, disabled)).value is False
    assert decide(PROJECTS_ROOMS, stored_values(disabled, enabled)).value is False


def test_office_rollout_is_independent_from_rooms() -> None:
    office = REGISTRY[ROOM_OFFICE]
    assert office.layers == ("company", "organization")
    assert office.requires == ()
    assert decide(ROOM_OFFICE, stored_values(PERSONAL)).value is True
    assert decide(ROOM_OFFICE, stored_values({})).value is True
    company = {"features": {ROOM_OFFICE: True, PROJECTS_ROOMS: False}}
    assert decide(ROOM_OFFICE, stored_values(company)).value is True
    assert (
        decide(ROOM_OFFICE, stored_values(company, {"features": {ROOM_OFFICE: False}})).value
        is False
    )


def _on(value: bool) -> dict[str, object]:
    return {"features": {CHAT_STEER: value}}


@pytest.fixture(autouse=True)
def _not_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)


STANDARD = (
    PROJECTS_ROOMS,
    ROOM_OFFICE,
    CHAT_STEER,
    CHAT_GOALS,
    CHAT_WORK_NOTIFICATIONS,
    AGENTS_ASYNC_SUBAGENTS,
)


@pytest.mark.parametrize("key", STANDARD)
def test_standard_features_preserve_previous_defaults_and_explicit_stops(key: str) -> None:
    legacy = {"feature_defaults": "legacy"}
    assert decide(key, stored_values(legacy)).value is False
    assert decide(key, stored_values({**legacy, "features": {key: True}})).value is True
    for tenant in ({}, PERSONAL):
        state = decide(key, stored_values(tenant))
        assert (state.value, state.source, state.blocked_by, state.reason) == (
            True,
            "default",
            None,
            None,
        )
        disabled = {**tenant, "features": {key: False}}
        assert (
            decide(key, stored_values(disabled, {"features": {key: True}})).blocked_by == "company"
        )
        assert decide(key, stored_values(tenant, disabled)).blocked_by == "organization"


def test_private_context_and_consent_are_separate_from_standard_features() -> None:
    for tenant in ({}, PERSONAL):
        for key in (CHAT_PAST_CONVERSATIONS, CONVERSATION_MESSAGES):
            assert decide(key, stored_values(tenant)).value is (tenant == PERSONAL)
        assert decide(CONVERSATION_MESSAGES_RECEIVE, stored_values(tenant)).value is False
        assert decide(CHAT_WORKSPACE, stored_values(tenant)).value is False
    opted_out = stored_values(PERSONAL, {}, {CHAT_PAST_CONVERSATIONS: False})
    assert decide(CHAT_PAST_CONVERSATIONS, opted_out).blocked_by == "user"


def test_the_company_turns_it_on_for_its_organizations() -> None:
    decided = decide(CHAT_STEER, stored_values(_on(True), {}))

    assert (decided.value, decided.source) == (True, "company")


def test_an_organization_can_turn_off_what_the_company_allows() -> None:
    decided = decide(CHAT_STEER, stored_values(_on(True), _on(False)))

    assert (decided.value, decided.source, decided.blocked_by, decided.reason) == (
        False,
        "organization",
        "organization",
        "organization_off",
    )


def test_an_organization_value_left_from_before_cannot_exceed_the_company() -> None:
    decided = decide(CHAT_STEER, stored_values(_on(False), _on(True)))

    assert (decided.value, decided.blocked_by, decided.reason) == (False, "company", "company_off")


def test_the_operator_stop_wins_over_every_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", False)

    decided = decide(CHAT_STEER, stored_values({**PERSONAL, **_on(True)}, _on(True)))

    assert (decided.value, decided.blocked_by, decided.reason) == (
        False,
        "operator",
        "operator_stop",
    )


def test_values_that_are_not_real_switch_values_are_ignored() -> None:
    for junk in (1, "true", None, {"on": True}):
        decided = decide(CHAT_STEER, stored_values({"features": {CHAT_STEER: junk}}))
        assert (decided.value, decided.source) == (True, "default")
    assert decide(CHAT_STEER, stored_values({"features": "broken"})).value is True


def test_a_user_choice_falls_back_to_the_default() -> None:
    assert decide(CHAT_RUNNING_ENTER, Stored()).value == "queue"
    assert decide(CHAT_RUNNING_ENTER, Stored(user={CHAT_RUNNING_ENTER: "later"})).value == "queue"

    chosen = decide(CHAT_RUNNING_ENTER, Stored(user={CHAT_RUNNING_ENTER: "steer"}))

    assert (chosen.value, chosen.source) == ("steer", "user")


def test_an_organization_cannot_save_more_than_the_company_allows() -> None:
    with pytest.raises(ValidationError) as refused:
        check_storable(CHAT_STEER, "organization", True, stored_values(_on(False)))
    assert refused.value.code == "SETTING_EXCEEDS_PARENT"

    allowed = stored_values(_on(True))
    assert check_storable(CHAT_STEER, "organization", True, allowed) is True
    assert check_storable(CHAT_STEER, "organization", False, stored_values({})) is False
    assert check_storable(CHAT_STEER, "organization", None, stored_values({})) is None
    assert check_storable(CHAT_STEER, "organization", True, stored_values(PERSONAL)) is True


def test_the_operator_stop_does_not_hide_a_company_that_has_it_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", False)

    with pytest.raises(ValidationError):
        check_storable(CHAT_STEER, "organization", True, stored_values({}))
    with pytest.raises(ValidationError):
        check_storable(CHAT_STEER, "company", True, stored_values({}))
    assert check_storable(CHAT_STEER, "company", False, stored_values({})) is False


def test_a_value_or_layer_the_setting_does_not_have_is_refused() -> None:
    stored = stored_values(_on(True))
    for key, layer, value in (
        (CHAT_STEER, "user", True),
        (CHAT_STEER, "operator", False),
        ("chat.unknown", "company", True),
    ):
        with pytest.raises(ValidationError) as refused:
            check_storable(key, layer, value, stored)  # type: ignore[arg-type]
        assert refused.value.code == "SETTING_UNKNOWN"
    for value in ("yes", 1, ["steer"]):
        with pytest.raises(ValidationError) as refused:
            check_storable(CHAT_STEER, "company", value, stored)
        assert refused.value.code == "SETTING_VALUE_INVALID"
    with pytest.raises(ValidationError):
        check_storable(CHAT_RUNNING_ENTER, "user", True, stored)
    assert check_storable(CHAT_RUNNING_ENTER, "user", "steer", stored) == "steer"


def test_a_feature_is_off_while_the_one_it_needs_is_off() -> None:
    registry = {
        "base": Setting("base", ("company",), {"personal": True, "company": False}),
        "extra": Setting(
            "extra", ("company", "user"), {"personal": True, "company": True}, requires=("base",)
        ),
    }

    blocked = decide("extra", stored_values({}), registry=registry)
    assert (blocked.value, blocked.blocked_by, blocked.reason) == (
        False,
        "company",
        "requires:base",
    )

    stored = stored_values({"features": {"base": True}})
    assert decide("extra", stored, registry=registry).value is True
    off = decide("extra", Stored(company={"base": True}, user={"extra": False}), registry=registry)
    assert (off.value, off.source, off.blocked_by) == (False, "user", "user")
    with pytest.raises(ValidationError):
        check_storable("extra", "user", True, Stored(company={"extra": False}), registry=registry)

    with pytest.raises(ValidationError):
        check_storable("extra", "company", True, Stored(), registry=registry)
