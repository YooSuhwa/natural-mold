from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.async_tasks import results
from app.conversation_gate.decisions import GateRejected
from app.models.guardrail_template import GuardrailTemplate, GuardrailTemplateVersion
from app.models.organization import Tenant
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import moldy_results
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_returns import configured as configured
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_returns import main_run as main_run


async def _require_email_guard(db, action: str) -> GuardrailTemplate:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    template_id = uuid4()
    rule = {
        "id": "locked",
        "stages": ["llm_send" if action == "redact" else "input", "output"],
        "packs": ["common"],
        "entities": ["EMAIL"],
        "action": action,
    }
    tenant.settings = {
        **tenant.settings,
        "guardrails": {"mode": "enforced", "default_template": f"company:{template_id}"},
    }
    template = GuardrailTemplate(
        id=template_id,
        tenant_id=tenant.id,
        name="Private chat policy",
        status="published",
        published_version=1,
        draft_rules=[rule],
    )
    db.add_all(
        [
            template,
            GuardrailTemplateVersion(
                tenant_id=tenant.id, template_id=template_id, version=1, rules=[rule]
            ),
        ]
    )
    await db.commit()
    return template


@pytest.fixture
async def enforced(db, main_run):
    await _publish_policy(db, ConversationGateConfig(web_mode="off", required_detector="common"))
    return await _require_email_guard(db, "redact")


async def strengthen(db, template):
    template.published_version = 2
    db.add(
        GuardrailTemplateVersion(
            tenant_id=template.tenant_id,
            template_id=template.id,
            version=2,
            rules=[{**template.draft_rules[0], "action": "block"}],
        )
    )
    await db.commit()


async def test_result_rechecks_company_rules_before_read_and_after_inspection(
    db, enforced, ended, monkeypatch
):
    notice = await results.deliver_result(db, ended, OWNER)
    assert notice and notice.input
    await db.commit()
    raw = "report@example.invalid"
    answer = AsyncMock(return_value="기록 " + raw)
    monkeypatch.setattr(results, "task_answer", answer)
    value = await moldy_results.result_payload(db, OWNER, notice.input)
    assert raw not in str(value) and "기록" in str(value) and "이메일" in str(value)

    async def changed(*args, **kwargs):
        await strengthen(db, enforced)
        return raw

    answer.side_effect = changed
    with pytest.raises(GateRejected):
        await moldy_results.result_payload(db, OWNER, notice.input)
    with pytest.raises(GateRejected):
        await moldy_results.result_payload(db, OWNER, notice.input)
    assert answer.await_count == 2


async def test_decisions_history_and_neighbors_recheck_company_template(
    db, enforced, main_run, monkeypatch
):
    from app.agent_runtime.moldy_platform import ReadRequest
    from app.models.conversation import Conversation
    from app.schemas.ag_ui_snapshot import AgUiSnapshot
    from app.schemas.moldy import MainContext
    from app.services import moldy_history

    cid = UUID(main_run["conversation_id"])
    main = MainContext.model_validate(main_run["main"])
    conv = await db.get_one(Conversation, cid)
    from app.services.ag_ui_snapshot import conversation_output_policy

    policy = await conversation_output_policy(db, conv, OWNER)
    assert policy
    raw = "test@example.invalid"
    snap = AgUiSnapshot.model_validate(
        {
            "thread_id": str(cid),
            "output_policy_version": policy.version,
            "active_tip_message_id": "decision",
            "messages": [{"role": "user", "id": "decision", "content": "결정: 기록 = " + raw}],
            "message_links": [
                {
                    "message_id": "decision",
                    "physical_run_id": main_run["typed_args"]["instruction_ref"],
                }
            ],
        }
    )
    monkeypatch.setattr(moldy_history, "load_ag_ui_snapshot", AsyncMock(return_value=snap))

    async def read(kind, query="기록"):
        return await moldy_history.lookup(
            db, OWNER, conv, main, ReadRequest(kind=kind, query=query)
        )

    for kind in ["decisions", "history"]:
        result = await read(kind)
        assert raw not in str(result) and "이메일" in str(result)
    ref = result["items"][0]["ref"]
    assert (await read("history_range", ref))["items"] == result["items"]
    await strengthen(db, enforced)
    with pytest.raises(GateRejected):
        await read("history_range", ref)
