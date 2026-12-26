from dataclasses import replace
from uuid import uuid4

from app.database import tenant_session
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, TestSession


async def _foreign_memberships():
    owner = unit_context(TEST_USER_ID)
    async with TestSession.begin() as db:
        tenant = Tenant(name="다른 회사", slug="other-company", secrets_namespace="other-company")
        db.add(tenant)
        await db.flush()
        db.add(TenantMember(tenant_id=tenant.id, user_id=owner.user_id))
        actors = {}
        for field, company in (("tenant_id", tenant.id), ("org_id", owner.tenant_id)):
            org = Organization(name="다른 조직", slug=uuid4().hex, tenant_id=company)
            db.add(org)
            await db.flush()
            db.add(OrganizationMember(tenant_id=company, org_id=org.id, user_id=owner.user_id))
            actors[field] = replace(owner, tenant_id=company, org_id=org.id)
        actors["user_id"] = await ensure_unit_scope(
            db, CurrentUser(id=uuid4(), email="other@fixture.test", name="다른 사용자")
        )
        return actors


def _bind_actor(overrides, patch, sessions, actor):
    async def scoped():
        async with tenant_session(actor, maker=sessions) as db:
            yield db

    caller = CurrentUser(id=actor.user_id, email="actor@fixture.test", name="다른 범위")
    if sessions is not None:
        patch.setitem(overrides, get_db, scoped)
    patch.setitem(overrides, get_current_user, lambda: caller)
    patch.setitem(overrides, get_org_context, lambda: actor)


async def assert_foreign_actors_cannot_access_evaluation(
    client,
    test_app,
    monkeypatch,
    *,
    path,
    current,
    run_id,
    trial_id,
    sessions=None,
):
    runs = f"{path}/runs"
    trials = f"{runs}/{run_id}/trials"
    feedback = f"{runs}/{run_id}/case-feedback"
    headers = {"If-Match": f'"{current.rsplit("/", 1)[-1]}"'}
    edit = {"name": "수정", "evals": [{"input": "변경할 사례"}]}
    for field, actor in (await _foreign_memberships()).items():
        with monkeypatch.context() as foreign:
            _bind_actor(test_app.dependency_overrides, foreign, sessions, actor)
            for denied in (
                await client.get(path),
                await client.get(f"{runs}?kind=agent"),
                await client.get(trials),
                await client.get(f"{trials}/{trial_id}"),
                await client.get(feedback),
                await client.post(f"{runs}/{run_id}/cancel", json={}),
                await client.put(feedback, json={"case_index": 7, "verdict": "agree"}),
                await client.delete(f"{feedback}/7"),
                await client.put(current, headers=headers, json=edit),
                await client.delete(current, headers=headers),
            ):
                assert denied.status_code == 404, (field, denied.request.url, denied.text)
                assert denied.json()["error"]["code"] == "SKILL_NOT_FOUND"
