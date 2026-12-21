from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.authz.moldy_private import expire_access
from app.exceptions import AppError, ConflictError
from app.models.moldy_access import AccessPreference, AccessSession, PrivateDraft
from app.services.moldy_drafts import store_locked
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_access import (
    accounts as accounts,
)
from tests.test_moldy_access import (
    apply,
    command,
    fresh,
    prepare,
)
from tests.test_moldy_access import (
    ready as ready,
)
from tests.test_moldy_sessions import configured as configured

DRAFTS = "/api/moldy/drafts"


async def test_saved_text_is_private_and_one_command_has_only_one_copy(db, client, ready):
    ctx = unit_context(TEST_USER_ID)
    pref = (await db.scalars(select(AccessPreference))).one()
    first, second = uuid4(), uuid4()
    text = "수요일 오후 다섯 시에 독서 모임이 열려요."
    uid = await store_locked(db, ctx, pref, first, text)
    await db.commit()
    assert await store_locked(db, ctx, pref, first, text) == uid
    with pytest.raises(ConflictError):
        await store_locked(db, ctx, pref, first, text + " 새 내용")
    other = await store_locked(db, ctx, pref, second, text)
    assert uid != other
    await db.commit()
    saved = await db.get_one(PrivateDraft, uid)
    assert text not in saved.encrypted
    page = await client.get(DRAFTS)
    assert page.status_code == 200
    assert text not in page.text
    assert {row["id"] for row in page.json()["items"]} == {str(uid), str(other)}
    assert page.headers["cache-control"] == "no-store"
    assert (await client.get(f"{DRAFTS}/{uid}")).json()["text"] == text
    assert (await client.get(f"{DRAFTS}/{uuid4()}")).status_code == 404
    assert (await client.get(DRAFTS, params={"cursor": str(uuid4())})).status_code == 404
    with pytest.raises(AppError):
        await store_locked(db, unit_context(uuid4()), pref, uuid4(), "다른 사람의 요청")
    await apply(client, command(ready))
    await db.refresh(pref)
    with pytest.raises(ConflictError):
        await store_locked(db, ctx, pref, uuid4(), "변경")
    assert (await client.get(f"{DRAFTS}/{uid}")).json()["text"] == text
    assert await db.scalar(select(func.count()).select_from(PrivateDraft)) == 2


async def test_time_cleanup_preserves_preference_and_expired_receipt_never_reactivates(
    db, client, ready
):
    original = await prepare(client, ready)
    await apply(client, original)
    await expire_access(db, datetime.now(UTC) + timedelta(hours=1))
    await db.commit()
    assert await db.scalar(select(func.count()).select_from(AccessSession)) == 0
    assert (await apply(client, original))["effective"] == "standard"
    new = await fresh(client)
    second = await prepare(client, new)
    await expire_access(db, datetime.now(UTC), all_logins=True)
    await db.commit()
    assert (await client.put("/api/moldy/access", json=second)).status_code == 404
    assert (await fresh(client))["access"]["preferred"] == "standard"


async def test_two_copies_cannot_be_swapped_and_neither_audit_nor_list_contains_text(
    db, client, ready
):
    from app.models.audit_event import AuditEvent

    ctx = unit_context(TEST_USER_ID)
    pref = (await db.scalars(select(AccessPreference))).one()
    for text in ("인쇄본 가져오기", "이번 달 도서 선정"):
        await store_locked(db, ctx, pref, uuid4(), text)
    a, b = (await db.scalars(select(PrivateDraft))).all()
    a.encrypted, b.encrypted = b.encrypted, a.encrypted
    await db.commit()
    for row in (a, b):
        assert (await client.get(f"{DRAFTS}/{row.id}")).status_code == 404
    events = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == "moldy.draft_saved"))
    ).all()
    assert len(events) == 2
    assert all(
        "인쇄본" not in str(vars(event)) and "도서 선정" not in str(vars(event)) for event in events
    )
