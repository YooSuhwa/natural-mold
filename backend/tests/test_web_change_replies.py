from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateRejected
from app.models.conversation import Conversation
from app.models.organization import Organization, Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.execution_contract.identity import ContractError
from app.team.delivery import pending
from app.team.history import history
from app.team.messages import send
from tests.test_team_messages import setup

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


@pytest.mark.parametrize("change", ["access", "block", "redact"])
async def test_queued_reply_is_rechecked_on_delivery_and_read(
    db: AsyncSession, change: str
) -> None:
    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: {"web_mode": "off"},
        WEB_PUBLISHED_KEY: False,
    }
    await db.commit()
    marker = f"{uuid4().hex}@example.invalid"
    question = await send(db, a, "q", "question", "범위?", to=b.task_id)
    reply = await send(db, b, "answer", "reply", marker, question_id=question.id)
    await db.commit()
    mid = reply.id
    assert marker in str((await history(db, ctx, conv))["messages"])
    assert marker in (await pending(db, a, mid))[-1]
    if change == "access":
        org = await db.get_one(Organization, ctx.org_id)
        org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": False}}
    else:
        config = ConversationGateConfig(
            web_mode="enforce", on_detection="block" if change == "block" else "redact"
        )
        tenant.settings = {
            **tenant.settings,
            SETTINGS_KEY: config.model_dump(mode="json"),
            WEB_PUBLISHED_KEY: True,
        }
    await db.commit()
    assert marker not in str(await history(db, ctx, conv))
    with pytest.raises((ContractError, GateRejected)):
        await pending(db, a, mid)
    await db.refresh(reply)
    assert reply.read_at is None and reply.state not in ("consumed", "dispatched")
