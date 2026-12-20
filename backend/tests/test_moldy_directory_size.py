from collections.abc import Sequence
from uuid import UUID

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import AGENT_PERMISSIONS
from app.authz.client import AuthzUnavailable, CheckQuery, Consistency
from app.authz.fake import FakeAuthz
from app.authz.principal import Principal
from app.authz.service import AuthzService
from app.models.agent import Agent
from tests.authz.agent_route_fixture import ME, OTHER_USER_ID, authz_override, seed_agent
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_search import SEARCH
from tests.test_moldy_sessions import configured as configured


class MeasuredStore:
    def __init__(self, permitted: set[str], *, fail_at: int = 0) -> None:
        self.store = FakeAuthz(
            allowed=frozenset(
                (ME, permission, f"agent:{key}")
                for key in permitted
                for permission in AGENT_PERMISSIONS
            )
        )
        self.pages: list[Sequence[CheckQuery]] = []
        self.consistencies: list[Consistency] = []
        self.fail_at = fail_at
        self.check = self.store.check
        self.list_objects = self.store.list_objects

    async def batch_check(
        self, queries: Sequence[CheckQuery], *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> tuple[bool, ...]:
        self.pages.append(queries)
        self.consistencies.append(consistency)
        if len(queries) > 200 or len(self.pages) == self.fail_at:
            raise AuthzUnavailable("batch_check")
        return await self.store.batch_check(queries, consistency=consistency)


def enforcing(store: MeasuredStore) -> AuthzService:
    return AuthzService(store, mode="enforce", enforce_types=frozenset({"agent"}))


async def test_scoped_directory_filters_1000_names_and_rechecks_only_matching_runs(
    db: AsyncSession,
    configured: UUID,
    test_app: FastAPI,
    client: AsyncClient,
) -> None:
    shared = await seed_agent(name="봄 정원", owner=OTHER_USER_ID, grant_to_me=True)
    unrelated = await seed_agent(name="봄 정원", owner=OTHER_USER_ID)
    people = [
        Agent(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            model_id=configured,
            name=f"후보 {i}",
            system_prompt="private content",
        )
        for i in range(998)
    ]
    people[0].description = "정원 봄 식물"
    people[1].name = "봄정원"
    db.add_all(people)
    await db.commit()
    owner = str(people[0].id)
    denied = str(people[1].id)
    store = MeasuredStore({shared, unrelated, owner})
    body = {"kinds": ["agent"], "trigger": "+", "query": "봄 정원"}
    with authz_override(test_app, enforcing(store)):
        result = await client.post(SEARCH, json=body)
    assert result.status_code == 200, result.text
    assert [r["id"] for r in result.json()["items"]] == [shared, owner]
    assert denied not in result.text and unrelated not in result.text
    assert "private content" not in result.text
    assert [(q.user, q.relation) for page in store.pages for q in page] == [(ME, "can_run")] * 3
    assert {q.object for page in store.pages for q in page} == {
        f"agent:{k}" for k in (shared, owner, denied)
    }
    with authz_override(test_app, enforcing(MeasuredStore(set()))):
        assert not (await client.post(SEARCH, json=body)).json()["items"]
    with authz_override(test_app, enforcing(MeasuredStore({owner}, fail_at=1))):
        refused = await client.post(SEARCH, json=body)
    assert refused.status_code == 503
    assert shared not in refused.text and owner not in refused.text


async def test_all_permissions_are_checked_in_bounded_pages_without_partial_responses(
    db: AsyncSession,
    configured: UUID,
    test_app: FastAPI,
    client: AsyncClient,
) -> None:
    agents = [
        Agent(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            model_id=configured,
            name=f"자료 {i}",
            system_prompt="private content",
        )
        for i in range(211)
    ]
    db.add_all(agents)
    await db.commit()
    permitted = {str(a.id) for a in agents[1:]}
    store = MeasuredStore(permitted)
    with authz_override(test_app, enforcing(store)):
        result = await client.get("/api/agents/summary")
    assert result.status_code == 200, result.text
    assert len(result.json()) == len(permitted)
    assert {item["id"] for item in result.json()} == permitted
    assert all(item["my_permissions"] == list(AGENT_PERMISSIONS) for item in result.json())
    assert max(map(len, store.pages)) <= 200
    assert sum(map(len, store.pages)) == len(agents) + len(permitted) * len(AGENT_PERMISSIONS)
    with authz_override(test_app, enforcing(MeasuredStore(permitted, fail_at=3))):
        refused = await client.get("/api/agents/summary")
    assert refused.status_code == 503
    assert "자료" not in refused.text and not any(key in refused.text for key in permitted)


async def test_thousand_permissions_recheck_pending_revocation_after_last_page() -> None:
    keys = [f"agent:{index}" for index in range(1000)]
    store = MeasuredStore({str(i) for i in range(1000)})

    class RevokedDuringCheck:
        async def blocked(self, p: Principal, objs: Sequence[str]) -> frozenset[str]:
            assert len(store.pages) == 5
            assert list(objs) == keys
            return frozenset((keys[0], keys[500], keys[-1]))

    service = AuthzService(
        store, mode="enforce", enforce_types=frozenset({"agent"}), overlay=RevokedDuringCheck()
    )
    principal = Principal.for_user(unit_context(TEST_USER_ID))
    visible = await service.filter_visible(
        principal, "can_run", keys, legacy=keys, consistency="HIGHER_CONSISTENCY"
    )
    assert visible == keys[1:500] + keys[501:-1]
    assert store.consistencies == ["HIGHER_CONSISTENCY"] * 5


async def test_broad_search_rechecks_authorized_prefix_and_hides_the_tail(
    db: AsyncSession,
    configured: UUID,
    test_app: FastAPI,
    client: AsyncClient,
) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    agents = [
        Agent(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            model_id=configured,
            name=f"정원 자료 {i}",
            system_prompt="private content",
            updated_at=now - timedelta(seconds=i),
        )
        for i in range(1000)
    ]
    db.add_all(agents)
    await db.commit()
    body = {"trigger": "@", "kinds": ["agent"], "query": "정원"}
    keys = [str(a.id) for a in agents]
    permitted = keys[1::2]
    store = MeasuredStore(set(permitted))

    async def search(permissions: MeasuredStore, cursor: str | None = None):
        with authz_override(test_app, enforcing(permissions)):
            return await client.post(SEARCH, json={**body, "cursor": cursor})

    first = await search(store)
    assert first.status_code == 200
    cursor = first.json()["next_cursor"]
    assert cursor
    assert [a["id"] for a in first.json()["items"]] == permitted[:20]
    assert keys[0] not in first.text
    assert sum(map(len, store.pages)) <= 100
    store.pages.clear()
    second = await search(store, cursor)
    assert second.status_code == 200
    assert [a["id"] for a in second.json()["items"]] == permitted[20:40]
    assert sum(map(len, store.pages)) <= 150
    assert (await search(MeasuredStore(set(permitted[1:])), cursor)).status_code == 409
    assert (await search(MeasuredStore({keys[0], *permitted}), cursor)).status_code == 409

    identical = await search(MeasuredStore(set(permitted[:21])))
    assert identical.json() == first.json()
    sparse = await search(MeasuredStore(set(keys[-12:])))
    assert [a["id"] for a in sparse.json()["items"]] == keys[-12:]
    assert sparse.json()["next_cursor"] is None
    failed = await search(MeasuredStore({keys[0]}, fail_at=2))
    assert failed.status_code == 503
    assert keys[0] not in failed.text and "정원" not in failed.text
