"""Phase 1 출시 게이트 — Listing 승인 (PRD §7, Spec §10.1).

새 service 동작 (M2.5 course correction):

* **기본 ``GET /api/marketplace/items``** (no ``?is_listed``) — Spec §10.1:
  owner OR system OR (public+published+is_listed=True) OR (restricted+ACL).
  ``visibility=unlisted``과 ``is_listed=False`` public은 list 결과에서 제외.
* **``?is_listed=true``** — explicit, default와 동일 결과 (명시적 토글 가드용).
* **``?is_listed=false``** — moderation 큐. owner의 미승인 + super_user에게
  공개 미승인 후보. ``visibility=unlisted``은 여전히 제외.
* **``visibility=unlisted``** — list에서 항상 제외. detail(``GET /items/{id}``)은
  authenticated user 모두 접근 가능 (direct-link sharing).
* **super_user** — 공개 심사와 플랫폼 항목을 관리하며, 미공유 개인 항목은 제외.

이 파일은 list 결과의 **포함/제외 매트릭스**를 가드한다. detail 접근 + ACL
permission 행렬은 ``test_marketplace_access.py``가 담당.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator

import pytest
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_current_user_optional,
    get_db,
    get_org_context,
    verify_csrf,
)
from app.models.marketplace import MarketplaceItem
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope
from tests.conftest import TestSession, override_get_db, register_session
from tests.shared_app import SharedApp

REGULAR_ID = uuid.UUID("aaaa1111-aaaa-1111-aaaa-1111aaaa1111")
SUPER_ID = uuid.UUID("bbbb2222-bbbb-2222-bbbb-2222bbbb2222")
SEED_OWNER_ID = uuid.UUID("cccc3333-cccc-3333-cccc-3333cccc3333")


def _user(uid: uuid.UUID, *, is_super: bool = False) -> CurrentUser:
    return CurrentUser(
        id=uid,
        email=f"{uid.hex[:8]}@test.com",
        name="U",
        is_super_user=is_super,
    )


async def _client_for_user(user: CurrentUser) -> AsyncClient:
    app = SharedApp()
    app.dependency_overrides[get_db] = override_get_db

    async def _user_override() -> CurrentUser:
        return user

    app.dependency_overrides[get_current_user] = _user_override
    app.dependency_overrides[get_current_user_optional] = _user_override

    async def declared_scope(db: AsyncSession = Depends(get_db)) -> OrgContext:
        return await ensure_unit_scope(db, user)

    app.dependency_overrides[get_org_context] = declared_scope

    async def _no_csrf() -> None:
        return None

    app.dependency_overrides[verify_csrf] = _no_csrf

    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


def _make_item(
    *,
    slug: str,
    visibility: str,
    status: str = "published",
    is_listed: bool = False,
    is_system: bool = False,
    owner_id: uuid.UUID | None = None,
) -> MarketplaceItem:
    return MarketplaceItem(
        id=uuid.uuid4(),
        resource_type="skill",
        owner_user_id=owner_id,
        is_system=is_system,
        is_listed=is_listed,
        name=slug,
        slug=slug,
        visibility=visibility,
        status=status,
        org_id=None if is_system else TEST_ORG_ID,
        tenant_id=None if is_system else TEST_TENANT_ID,
    )


@pytest.fixture
async def seeded(
    db_session: AsyncSession,
) -> dict[str, MarketplaceItem | uuid.UUID]:
    """Seed a fixed catalog covering the listed/unlisted matrix.

    Owner is ``SEED_OWNER_ID`` so the regular-user (``REGULAR_ID``) and
    super-user (``SUPER_ID``) clients can probe non-owner behaviour.
    """

    items: dict[str, MarketplaceItem | uuid.UUID] = {
        "public_listed": _make_item(
            slug="public-listed",
            visibility="public",
            is_listed=True,
            owner_id=SEED_OWNER_ID,
        ),
        "public_unlisted": _make_item(
            slug="public-unlisted",
            visibility="public",
            is_listed=False,
            owner_id=SEED_OWNER_ID,
        ),
        "unlisted_vis": _make_item(
            slug="unlisted-vis",
            visibility="unlisted",
            is_listed=False,
            owner_id=SEED_OWNER_ID,
        ),
        "system": _make_item(
            slug="system-item",
            visibility="system",
            is_system=True,
            is_listed=False,
        ),
        "regular_owned_private": _make_item(
            slug="regular-private",
            visibility="private",
            status="draft",
            is_listed=False,
            owner_id=REGULAR_ID,
        ),
        "regular_owned_unlisted": _make_item(
            slug="regular-unlisted",
            visibility="unlisted",
            status="published",
            is_listed=False,
            owner_id=REGULAR_ID,
        ),
    }
    for v in items.values():
        if isinstance(v, MarketplaceItem):
            db_session.add(v)
    await db_session.commit()
    return items


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with TestSession() as session:
        yield session


class TestDefaultListing:
    @pytest.mark.asyncio
    async def test_default_listing_excludes_unlisted_public_items(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """Spec §10.1 (M2.5 course correction).

        Default ``GET /items`` for a non-owner regular user must surface
        ONLY listed-public + system + owner's own + restricted-ACL items.
        ``public+is_listed=False`` and ``visibility=unlisted`` are both
        excluded from the list (detail is still reachable by direct ID).

        Prior version (before M2.5) returned everything visible — that
        leaked unlisted-public items to anyone scrolling the catalog.
        """

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items")
        assert resp.status_code == 200, resp.text
        slugs = {row["slug"] for row in resp.json()}

        assert "public-listed" in slugs
        assert "system-item" in slugs
        assert "regular-private" in slugs
        assert "regular-unlisted" in slugs

        assert "public-unlisted" not in slugs, (
            "Default catalog leaks public+is_listed=False item — "
            "Spec §10.1 위반 (M2.5 course correction 미적용)"
        )
        assert "unlisted-vis" not in slugs, (
            "visibility=unlisted must NEVER appear in list responses — "
            "Spec §7 'direct-link only' 위반"
        )

    @pytest.mark.asyncio
    async def test_owner_sees_own_unlisted_items_in_default_list(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """Owner check — the ``owner_user_id == current_user.id`` clause
        in ``_base_catalog_query`` must override the unlisted exclusion.

        Otherwise the user can't find their own draft after closing the
        publish wizard."""

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        assert "regular-private" in slugs
        assert "regular-unlisted" in slugs

    @pytest.mark.asyncio
    async def test_super_user_moderation_excludes_ungranted_private_resources(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """Moderation includes public/platform entries without private content access."""

        async with await _client_for_user(_user(SUPER_ID, is_super=True)) as client:
            resp = await client.get("/api/marketplace/items")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        for required in (
            "public-listed",
            "public-unlisted",
            "unlisted-vis",
            "system-item",
            "regular-unlisted",
        ):
            assert required in slugs, (
                f"super_user list missing {required!r} — moderation view broken"
            )

        assert "regular-private" not in slugs


@pytest.mark.asyncio
async def test_admin_set_item_listed_returns_projected_item(
    seeded: dict[str, MarketplaceItem | uuid.UUID],
) -> None:
    item = seeded["public_unlisted"]
    assert isinstance(item, MarketplaceItem)

    async with await _client_for_user(_user(SUPER_ID, is_super=True)) as client:
        resp = await client.post(
            f"/api/marketplace/admin/items/{item.id}/listed",
            json={"is_listed": True},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == str(item.id)
    assert body["is_listed"] is True


@pytest.mark.asyncio
async def test_items_page_returns_envelope_before_uuid_detail_route(
    seeded: dict[str, MarketplaceItem | uuid.UUID],
) -> None:
    async with await _client_for_user(_user(REGULAR_ID)) as client:
        resp = await client.get("/api/marketplace/items/page?limit=2&offset=0")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {
        "items",
        "limit",
        "offset",
        "total",
        "has_more",
        "next_offset",
    }
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert body["total"] == 4
    assert body["has_more"] is True
    assert body["next_offset"] == 2
    assert len(body["items"]) == 2


class TestIsListedFilter:
    @pytest.mark.asyncio
    async def test_is_listed_true_filter_narrows_to_explicitly_listed_items(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """``?is_listed=true`` is an explicit narrowing filter — intersects
        with the base visibility scope rather than replacing it.

        For a regular non-owner user that means: only items whose
        ``is_listed=True`` AND visible to the user remain. Owner items
        and system items with ``is_listed=False`` drop out. This is more
        restrictive than the default catalog view.
        """

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items?is_listed=true")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        assert slugs == {"public-listed"}, (
            f"?is_listed=true must intersect with the visibility scope; got {slugs}"
        )

    @pytest.mark.asyncio
    async def test_is_listed_false_filter_is_moderation_queue_for_super_user(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """``?is_listed=false`` surfaces the moderation queue.

        super_user sees ALL unlisted public items (the items awaiting
        approval) plus their own unlisted ones. ``visibility=unlisted`` is
        still excluded from list responses (direct-link semantics).
        """

        async with await _client_for_user(_user(SUPER_ID, is_super=True)) as client:
            resp = await client.get("/api/marketplace/items?is_listed=false")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}

        assert "public-unlisted" in slugs, (
            "Moderation view missing public+is_listed=False candidate — "
            "super_user cannot approve listings"
        )
        assert "public-listed" not in slugs

    @pytest.mark.asyncio
    async def test_is_listed_false_filter_surfaces_owner_unlisted(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """Regular user with ``?is_listed=false`` should still see their
        own unlisted items (owner clause stays active)."""

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items?is_listed=false")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        assert "regular-private" in slugs
        assert "regular-unlisted" in slugs


class TestVisibilityFilter:
    @pytest.mark.asyncio
    async def test_visibility_unlisted_excluded_from_lists_but_reachable_by_id(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """``visibility=unlisted`` is the "link-only" mode — list responses
        must NEVER include it, but detail (``GET /items/{id}``) keeps
        ungated access for any authenticated user (Spec §7).
        """

        target = seeded["unlisted_vis"]
        assert isinstance(target, MarketplaceItem)

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            list_resp = await client.get("/api/marketplace/items?visibility=unlisted")
            detail_resp = await client.get(f"/api/marketplace/items/{target.id}")

        assert list_resp.status_code == 200
        list_slugs = {row["slug"] for row in list_resp.json()}
        assert "unlisted-vis" not in list_slugs

        assert detail_resp.status_code == 200, detail_resp.text
        assert detail_resp.json()["slug"] == "unlisted-vis"

    @pytest.mark.asyncio
    async def test_visibility_system_filter_returns_system_items_only(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items?visibility=system")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        assert "system-item" in slugs
        assert "public-listed" not in slugs
        assert "public-unlisted" not in slugs


class TestCatalogDefaultView:
    @pytest.mark.asyncio
    async def test_visibility_public_plus_is_listed_true_is_clean_catalog(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """The recommended frontend default
        ``GET /items?visibility=public&is_listed=true`` must return ONLY
        approved public items.

        This is the user-facing catalog promise: only items super_user
        toggled to listed appear by default."""

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get("/api/marketplace/items?visibility=public&is_listed=true")
        assert resp.status_code == 200
        slugs = {row["slug"] for row in resp.json()}
        assert slugs == {"public-listed"}, (
            f"Catalog default leaked items: {slugs - {'public-listed'}}"
        )

    @pytest.mark.asyncio
    async def test_unlisted_public_reachable_via_direct_id(
        self, seeded: dict[str, MarketplaceItem | uuid.UUID]
    ) -> None:
        """``is_listed=False`` is not a security boundary — it's a
        catalog-discoverability flag. Direct-link sharing must still
        work (PRD §7 "링크를 가진 사용자만 접근")."""

        target = seeded["public_unlisted"]
        assert isinstance(target, MarketplaceItem)

        async with await _client_for_user(_user(REGULAR_ID)) as client:
            resp = await client.get(f"/api/marketplace/items/{target.id}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["slug"] == "public-unlisted"
        assert resp.json()["is_listed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("regular_owned_private", 404),
        ("system", 404),
        ("unlisted_vis", 404),
        ("public_unlisted", 200),
    ],
)
async def test_listing_commits_only_authorized_changes(seeded, key, expected, monkeypatch):
    from sqlalchemy import func, select

    from app.models.audit_event import AuditEvent

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    item = seeded[key]
    assert isinstance(item, MarketplaceItem)
    assert item.is_listed is False
    async with await _client_for_user(_user(SUPER_ID, is_super=True)) as client:
        response = await client.post(
            f"/api/marketplace/admin/items/{item.id}/listed", json={"is_listed": True}
        )
    async with TestSession() as db:
        saved = await db.get_one(MarketplaceItem, item.id)
        assert saved is not None
        changes = await db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "marketplace.admin_set_listed")
        )
        extra = await db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "marketplace.super_moderation")
        )
        assert (response.status_code, saved.is_listed, changes, extra) == (
            expected,
            expected == 200,
            int(expected == 200),
            0,
        )


@pytest.mark.parametrize(
    ("target", "state", "decision", "allowed"),
    [
        ("other_company", "published", True, False),
        ("other_company", "published", False, False),
        ("same_company", "published", True, False),
        ("approved", "published", True, True),
        ("approved", "draft", True, False),
        ("approved", "draft", False, True),
        ("same_org", "disabled", True, False),
        ("same_org", "disabled", False, True),
        ("same_org", "deprecated", True, False),
        ("same_org", "deprecated", False, True),
    ],
)
async def test_listing_scope(seeded, target, state, decision, allowed, monkeypatch):
    from sqlalchemy import select

    from app.models.audit_event import AuditEvent

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    item = seeded["public_unlisted"]
    assert isinstance(item, MarketplaceItem)
    async with TestSession() as db:
        row = await db.get_one(MarketplaceItem, item.id)
        row.status = state
        row.is_listed = not decision
        if target != "same_org":
            row.org_id = uuid.uuid4()
        if target == "other_company":
            row.tenant_id = uuid.uuid4()
        if target in {"approved", "other_company"}:
            row.tenant_publication = "approved"
        await db.commit()
    async with await _client_for_user(_user(SUPER_ID, is_super=True)) as http:
        for _ in range(2):
            res = await http.post(
                f"/api/marketplace/admin/items/{item.id}/listed", json={"is_listed": decision}
            )
            assert res.status_code == (200 if allowed else 404)
            if allowed:
                assert res.json()["is_listed"] is decision
    async with TestSession() as db:
        row = await db.get_one(MarketplaceItem, item.id)
        assert row.is_listed is (decision if allowed else not decision)
        events = list(
            await db.scalars(
                select(AuditEvent.action).where(
                    AuditEvent.action.in_(
                        ["marketplace.admin_set_listed", "marketplace.super_moderation"]
                    )
                )
            )
        )
        assert events == ["marketplace.admin_set_listed"] * (2 if allowed else 0)


@pytest.mark.parametrize(
    "failure",
    [
        "app.marketplace.service._project_item",
        "app.routers.marketplace._record_marketplace_item_audit",
    ],
)
async def test_listing_failure_rolls_back(seeded, monkeypatch, failure):
    from sqlalchemy import select

    from app.models.audit_event import AuditEvent

    item = seeded["public_unlisted"]
    assert isinstance(item, MarketplaceItem)

    async def broken(*args, **kwargs):
        raise RuntimeError("projection or audit failed")

    monkeypatch.setattr(failure, broken)
    async with await _client_for_user(_user(SUPER_ID, is_super=True)) as http:
        with pytest.raises(RuntimeError, match="projection or audit failed"):
            await http.post(
                f"/api/marketplace/admin/items/{item.id}/listed", json={"is_listed": True}
            )
    async with TestSession() as db:
        row = await db.get_one(MarketplaceItem, item.id)
        assert row.is_listed is False
        assert (
            await db.scalar(
                select(AuditEvent).where(AuditEvent.action == "marketplace.admin_set_listed")
            )
            is None
        )


@pytest.mark.parametrize(("operator", "expected"), [(False, "forbidden"), (True, "csrf_mismatch")])
async def test_listing_requires_csrf(raw_client, seeded, operator, expected):
    item = seeded["public_unlisted"]
    await register_session(
        raw_client,
        email="operator@example.com",
        name="Operator",
        password=str(uuid.uuid4()),
        super_first=operator,
    )
    response = await raw_client.post(
        f"/api/marketplace/admin/items/{item.id}/listed", json={"is_listed": True}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == expected
    async with TestSession() as db:
        assert (await db.get_one(MarketplaceItem, item.id)).is_listed is False
