"""A slow output reader checks the current authority before each prepared message."""

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.policy import current_web_output_policy
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import OrganizationMember, Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.ag_ui_read import ReadRequest, _Reader, ag_ui_run_response
from app.services.ag_ui_read_projection import CommittedProjection
from app.services.tenants.versioning import bump_timestamp
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_read_access import bearer
from tests.test_ag_ui_v1_read_recovery import _seed


@pytest.mark.parametrize("change", ["publish", "revoke"])
async def test_prepared_root_frame_obeys_publication_or_revocation(
    raw_client: AsyncClient,
    db: AsyncSession,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = await _seed(db, raw_client)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None

    source = str(chat.run_id)
    response = await ag_ui_run_response(
        await bearer(TEST_USER_ID), unit_context(TEST_USER_ID), chat.id, source
    )
    iterator = aiter(response.body_iterator)
    assert "X-Moldy-Output-Policy-Version" not in response.headers
    first = await anext(iterator)
    assert isinstance(first, bytes) and b'"type":"RUN_STARTED"' in first
    cursor = first.split(b"\n", 1)[0].removeprefix(b"id: ").decode()
    if change == "publish":
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        expected_code, http_status = "AG_UI_SNAPSHOT_REQUIRED", 409
    else:
        member = await db.get(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
        assert member is not None
        member.status = "suspended"
        expected_code, http_status = "AG_UI_READ_DENIED", 404
    await db.commit()

    end = await anext(iterator)
    assert isinstance(end, bytes) and expected_code.encode() in end and b"TEXT_MESSAGE" not in end
    assert b'"readInterrupted":true' in end
    with pytest.raises(StopAsyncIteration):
        await anext(iterator)
    if change == "publish":
        refreshed = await raw_client.get(f"{chat.url}/stream", params={"runId": source})
        assert refreshed.status_code == 200, refreshed.text
        current = await current_web_output_policy(db, TEST_TENANT_ID)
        assert current is not None
        assert refreshed.headers["X-Moldy-Output-Policy-Version"] == current.version

    async def unexpected_projection(*args: object, **kwargs: object) -> None:
        pytest.fail("obsolete or revoked cursor reached the projector")

    monkeypatch.setattr(CommittedProjection, "fold", unexpected_projection)
    for endpoint in ("events", "stream"):
        result = await raw_client.get(
            f"{chat.url}/{endpoint}", params={"runId": source, "after": cursor}
        )
        if change == "publish":
            assert result.status_code == http_status, result.text
            assert result.json()["error"]["code"] == expected_code
        else:
            assert result.status_code in {401, 403, 404}
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1


async def test_worker_claim_between_preflight_and_response_uses_same_authorized_receipt(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    chat = await _seed(db, raw_client)
    run = await db.get(ConversationRun, chat.run_id)
    assert run is not None
    queued = ConversationRunInput(
        conversation_id=chat.id,
        agent_id=run.agent_id,
        user_id=TEST_USER_ID,
        client_request_id="queued",
        status="pending",
        source="chat",
        position=1,
        input_payload={"messages": [{"role": "user", "content": "hello"}]},
    )
    db.add(queued)
    await db.flush()
    db.add(
        AgUiCommandReceipt(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            user_id=TEST_USER_ID,
            conversation_id=chat.id,
            public_run_id="web-queued",
            input_id=queued.id,
            request_digest="0" * 64,
            projection_version="1",
        )
    )
    await db.commit()
    reader = _Reader(
        ReadRequest(await bearer(TEST_USER_ID), unit_context(TEST_USER_ID), chat.id, "web-queued")
    )
    assert not (await reader.poll()).frames
    queued.run_id, queued.status = run.id, "claimed"
    await db.commit()

    await reader.check_delivery()
    frames = (await reader.poll()).frames
    assert frames[0].event["type"] == "RUN_STARTED"
    assert frames[-1].event["type"] == "RUN_FINISHED"
