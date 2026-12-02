"""Preview the same pending options against two companies under the non-owner app role."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models import Tenant
from app.models.organization import TenantRoleGrant
from app.routers.tenant_policies import company_context
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import conversation_gate_preview, conversation_run_queue_worker
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions


async def test_preview_resolves_both_sides_under_the_path_company(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", sessions)
    changes = ConversationGateConfig(web_mode="enforce", on_detection="redact")
    for tenant_id, action in [(lab.tenant_a, "block"), (lab.tenant_b, "redact")]:
        owner = actor(lab, tenant_id)
        user = CurrentUser(id=owner.context.user_id, name="Admin", email="admin@example.invalid")
        with lab.admin.begin() as seed:
            seed.execute(
                sa.insert(TenantRoleGrant).values(
                    tenant_id=tenant_id, user_id=user.id, role="admin"
                )
            )
            seed.execute(
                sa.update(Tenant)
                .where(Tenant.id == tenant_id)
                .values(
                    settings={
                        SETTINGS_KEY: {**changes.model_dump(mode="json"), "on_detection": action},
                        WEB_PUBLISHED_KEY: True,
                    }
                )
            )
        async with tenant_session(None, maker=sessions) as db:
            context = await company_context(tenant_id, user, db)
            result = await conversation_gate_preview.preview(db, context, changes)
            for path in ("web_ingress", "web_output"):
                assert result.paths[path].before.decision == (
                    "blocked" if action == "block" else "redacted"
                )
                assert result.paths[path].after.decision == "redacted"
            assert not db.in_transaction()
        foreign = lab.tenant_b if tenant_id == lab.tenant_a else lab.tenant_a
        for inaccessible in (foreign, uuid4()):
            async with tenant_session(None, maker=sessions) as db:
                with pytest.raises(AppError) as denied:
                    await company_context(inaccessible, user, db)
                assert denied.value.status == 404
