from uuid import uuid4

import pytest
from sqlalchemy import event

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.dependencies import CurrentUser, get_current_user
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope
from tests.conftest import TEST_USER_ID, make_agent, make_model


@pytest.mark.parametrize("operator", [True, False])
async def test_model_counts_switch_with_company(db, client, test_app, monkeypatch, operator):
    actor = CurrentUser(
        id=TEST_USER_ID, email="model@example.test", name="M", is_super_user=operator
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_current_user, lambda: actor)
    await ensure_unit_scope(db, actor)
    tenant = Tenant(id=uuid4(), name="B", slug="tb", secrets_namespace="tb")
    db.add(tenant)
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=actor.id))
    model = await make_model(db)
    peer_only = await make_model(db, model_name="other-only")
    orgs = [TEST_ORG_ID]
    for _ in range(3):
        await make_agent(db, model_id=model.id)
    for tid, name, count in [(TEST_TENANT_ID, "a2", 2), (tenant.id, "b1", 4)]:
        org = Organization(id=uuid4(), tenant_id=tid, name=name, slug=name)
        db.add(org)
        await db.flush()
        orgs.append(org.id)
        db.add(OrganizationMember(org_id=org.id, tenant_id=tid, user_id=actor.id))
        for _ in range(count):
            await make_agent(db, model_id=model.id, org_id=org.id, tenant_id=tid)
    await make_agent(db, model_id=peer_only.id, org_id=orgs[-1], tenant_id=tenant.id)
    await db.commit()

    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        statements.append(" ".join(statement.lower().split()))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        for org_id, expected in zip(orgs, [5, 5, 4], strict=True):
            client.cookies.set(ACTIVE_ORG_COOKIE, str(org_id))
            for hidden in (True, False):
                response = await client.get("/api/models", params={"include_hidden": hidden})
                if hidden and not operator:
                    assert response.status_code == 403
                    continue
                assert response.status_code == 200
                rows = {m["id"]: m for m in response.json()}
                row = rows[str(model.id)]
                assert row["agent_count"] == (expected if operator else 0)
                assert row["agent_count_scope"] == ("company" if operator else None)
                assert rows[str(peer_only.id)]["agent_count"] == int(
                    operator and org_id == orgs[-1]
                )
        if not operator:
            assert not any("join agents " in sql or "from agents " in sql for sql in statements)
            return
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    client.cookies.set(ACTIVE_ORG_COOKIE, str(TEST_ORG_ID))
    url = f"/api/models/{peer_only.id}"
    for response in [
        await client.patch(url, json={"kind": "embedding", "embedding_dimensions": 1536}),
        await client.delete(url),
    ]:
        assert response.status_code == 409
        assert (
            response.json()["error"]["message"]
            == "사용 중인 모델이라 변경하거나 삭제할 수 없습니다."
        )
    await db.refresh(peer_only)
    assert peer_only.kind == "chat"


async def test_operator_without_company_has_no_count(client, db):
    model = await make_model(db)
    await db.commit()
    response = await client.get("/api/models")
    assert response.status_code == 200
    row = next(m for m in response.json() if m["id"] == str(model.id))
    assert (row["agent_count"], row["agent_count_scope"]) == (0, None)
