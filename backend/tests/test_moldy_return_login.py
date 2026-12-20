"""Reopening a delivered task keeps its receipt and honors current organization permissions."""

from datetime import UTC, datetime
from uuid import uuid4

from app.async_tasks.results import deliver_result
from app.auth.password import hash_password
from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.organization import Organization
from app.models.user import User
from tests.test_conversation_inbox import OWNER
from tests.test_dashboard_analytics import BASE, grant
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured


async def test_relogin_does_not_requeue_results_or_restore_access(db, raw_client, ended):
    user = await db.get_one(User, OWNER.user_id)
    form = {"email": user.email, "password": uuid4().hex}
    user.hashed_password = hash_password(form["password"])
    user.email_verified_at = datetime.now(UTC)
    user.last_active_org_id = OWNER.org_id
    role = await grant(db, role="admin")
    receipt = await deliver_result(db, ended, OWNER)
    assert receipt and receipt.input
    await db.commit()
    before = await effects(db)

    async def login():
        res = await raw_client.post("/api/auth/login", json=form)
        assert res.status_code == 200
        return {"X-CSRF-Token": res.json()["csrf_token"]}

    headers = await login()
    assert (await raw_client.get(HOME)).json()["unread_work_count"] == 1
    work = (await raw_client.get(WORK)).json()["items"][0]
    assert work["result_refs"] == [str(ended.child_run_id)]
    snap = (await raw_client.get(f"{BASE}/overview?scope=org")).json()
    assert (await raw_client.post("/api/auth/logout", headers=headers)).is_success
    assert (await raw_client.get(WORK)).status_code == 401

    org = await db.get_one(Organization, OWNER.org_id)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.delete(role)
    await db.commit()
    headers = await login()
    assert (await raw_client.get(HOME)).json()["status"] == "restricted"
    assert (await raw_client.post(SESSIONS, json=request(), headers=headers)).status_code == 404
    for tab in ("overview", "agents", "organizations", "costs"):
        denied = await raw_client.get(
            f"{BASE}/{tab}", params={"scope": "org", "as_of": snap["as_of"]}
        )
        assert denied.status_code == 404 and "billing" not in denied.text
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await raw_client.get(WORK)).json()["items"] == [work]
    assert (await raw_client.get(HOME)).json()["unread_work_count"] == 1
    assert await deliver_result(db, ended, OWNER) is None
    assert before == await effects(db)
