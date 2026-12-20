"""The first private main turn and the document-capable runtime expose the same tools."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime.moldy_platform import NAME, PROMPT, VISUAL
from app.chat_recovery.fence import claim_run_owner
from app.chat_recovery.identity import RecoveryPolicyChanged
from app.guardrails.tool_risk import ToolRiskPolicy
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import SESSIONS, request
from tests.test_moldy_sessions import configured as configured
from tests.test_tool_manifest_p17 import _cfg, _prepare
from tests.test_tool_manifest_p17 import _runtime as _runtime


async def test_enroll_only_main_draft_on_first_web_send(
    db, client, configured, monkeypatch, detached_reader
) -> None:
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)
    address = (await client.post(SESSIONS, json=request())).json()
    cid = UUID(address["execution_conversation_id"])
    main = {
        k: address[k]
        for k in ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
    }
    body = _body(cid)
    body["forwardedProps"] = {"moldy": {"operation": "send", "main": main, "strategy": "enqueue"}}
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    queued = (await db.scalars(select(ConversationRunInput))).one()
    assert queued.execution_request_id is not None
    assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    assert (await db.scalars(select(ConversationRunInput))).one().id == queued.id
    wake.assert_awaited_once()


@pytest.mark.parametrize(
    "mode", ["main", "child", "new_agent", "wrong_org", "disabled", "previous", "inbox", "notice"]
)
async def test_non_prepared_chat_preserves_main_tool_scope(
    db, configured, main_run, monkeypatch, mode
) -> None:
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    ctx = unit_context(TEST_USER_ID)
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=ctx,
            source="chat",
            input_preview="show a chart",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    if mode == "previous":
        run.metadata_json = {NAME: main_run["main"]}
    elif mode == "inbox":
        run.metadata_json = {**run.metadata_json, "inbox_source": "subagent_result"}
    elif mode == "notice":
        run.metadata_json = {**run.metadata_json, "moldy_result_notice": {"kind": "notice"}}
    await transition_run(db, run, "running", worker_instance_id="runtime-main")
    fence = claim_run_owner(run, "runtime-main")
    await db.commit()
    assert fence.contract_version == 1
    cfg = _cfg(str(parent.conversation_id), str(parent.agent_id), [])
    if mode == "wrong_org":
        cfg.org_context = replace(ctx, org_id=uuid4())
        with pytest.raises(RecoveryPolicyChanged):
            await _prepare(monkeypatch, cfg, fence)
        return
    if mode == "new_agent":
        cfg.agent_id = str(uuid4())
    elif mode == "disabled":
        cfg.tool_risk = ToolRiskPolicy(actions={"read_only": "block"})
    from app.agent_runtime.moldy_platform import main_tools_scope
    from app.services.moldy_platform import read

    with main_tools_scope(fence, read):
        components = await _prepare(monkeypatch, cfg, fence, root=mode != "child")
    names = [tool.name for tool in components.tools]
    expected = {NAME, VISUAL, "web_search", "web_scraper"}
    if mode == "main":
        assert all(names.count(key) == 1 for key in expected)
        assert PROMPT in components.system_prompt
    else:
        assert not expected.intersection(names)
