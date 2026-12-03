"""A cursor cannot disclose or transfer a private timeline position."""

from uuid import UUID, uuid4

import pytest

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.services import room_timeline_cursor as cursors

type Binding = tuple[OrgContext, UUID, UUID | None, str, cursors.Purpose]


def test_journal_position_is_opaque_and_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    actor = OrgContext(uuid4(), uuid4(), uuid4())
    room, assignment = uuid4(), uuid4()
    small = cursors.TimelinePosition(9, 7)
    large = cursors.TimelinePosition(15000000, 1000000)
    args: Binding = (actor, room, None, "active-period-and-policy", "history")
    old, again, long = (cursors.seal_position(*args, item) for item in (small, small, large))
    assert old != again
    assert len(old) == len(long)
    assert cursors.open_position(old, *args) == small
    others: tuple[Binding, ...] = (
        (OrgContext(actor.org_id, actor.tenant_id, uuid4()), *args[1:]),
        (actor, uuid4(), *args[2:]),
        (actor, room, assignment, *args[3:]),
        (*args[:3], "new-period-or-policy", "history"),
        (*args[:4], "stream"),
    )
    for different in others:
        with pytest.raises(AppError, match="현재 룸 상태"):
            cursors.open_position(old, *different)
    for invalid in ("", old[:40], old[:-23] + "AAAA", "가" * 300):
        with pytest.raises(AppError) as denied:
            cursors.open_position(invalid, *args)
        assert (denied.value.status, denied.value.code) == (409, "AG_UI_SNAPSHOT_REQUIRED")
    now = cursors.time.time()
    monkeypatch.setattr(cursors.time, "time", lambda: now + 2 * 24 * 3600)
    with pytest.raises(AppError):
        cursors.open_position(old, *args)
