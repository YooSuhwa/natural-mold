"""Protected web lookups keep directory routing identifiers away from the model."""

import json
from uuid import UUID

import pytest
from langchain_core.messages import ToolMessage

from app.agent_runtime.moldy_platform import NAME, tool
from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.policy import current_web_ingress_policy
from app.conversation_gate.private_inputs import tool_scope
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_returned_turns import config

AGENT = UUID("2a5c7c51-c212-462f-a0eb-75b1b13816fc")
CALL = "call_directory"


@pytest.mark.parametrize("mode", ["block", "mask", "off"])
async def test_protected_directory_result(db, main_run, configured, mode):
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    await config(db, mode)
    ctx = unit_context(TEST_USER_ID)
    admission = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=ctx,
            source="chat",
            input_preview="directory",
        ),
    )
    run = await db.get_one(ConversationRun, admission.run_id)
    await transition_run(db, run, "running", worker_instance_id="test-directory")
    db.add(
        Agent(
            id=AGENT,
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            name="Atlas",
            model_id=configured,
            system_prompt="private prompt",
            description="ocean research",
        )
    )
    await db.commit()
    fence = claim_run_owner(run, "test-directory")
    await db.commit()
    policy = await current_web_ingress_policy(db, TEST_TENANT_ID)
    assert (policy.mode == "off") == (mode == "off")
    with run_fence_scope(fence), tool_scope(policy, None, CALL):
        response = await tool(read).ainvoke({"kind": "agent", "query": "Atlas"})
        assert json.loads(response)["items"][0]["name"] == "Atlas"
        assert "private prompt" not in response
        if mode == "off":
            assert f"/agents/{AGENT}" in response
            return
        assert str(AGENT) not in response and "/agents/" not in response
        message = ToolMessage(name=NAME, id="reply", tool_call_id=CALL, content=response)
        for direction in ("egress", "ingress"):
            assert (await safe_message(policy, message, direction=direction)).content == response
        if mode == "block":
            invalid = message.model_copy(update={"content": response + " postal 123-456"})
            with pytest.raises(GateRejected):
                await safe_message(policy, invalid, direction="egress")
        await db.refresh(run)
        assert str(AGENT) in str(run.metadata_json)
        claim_run_owner(run, "test-another-worker")
        await db.commit()
        with pytest.raises(RunOwnershipLost):
            await tool(read).ainvoke({"kind": "agent", "query": "Atlas"})


def projected(run, kind="agent", call=CALL, **options):
    from app.conversation_gate.policy import GatePolicy
    from app.services.moldy_directory_links import for_model

    row = {
        "name": "Atlas",
        "url": f"/agents/{AGENT}",
        "kind": "agent",
        "description": "retain text for inspection",
    }
    result = {"items": [row], **options}
    policy = GatePolicy(tenant_id=TEST_TENANT_ID, mode="enforce", surface="web_chat")
    with tool_scope(policy, None, call):
        return for_model(run, kind, result)


@pytest.mark.parametrize(
    "case",
    [
        "original",
        "wrong_call",
        "wrong_kind",
        "other_run",
        "renamed",
        "address",
        "swapped",
        "missing",
        "fallback",
        "fallback_other_call",
        "duplicate",
    ],
)
def test_receipt_bound_to_proven_lookup(case):
    from uuid import uuid4

    from app.services.ag_ui_agent_results import _read_links

    run = ConversationRun(id=uuid4(), tenant_id=TEST_TENANT_ID)
    data = {"reference_only": True, **projected(run)}
    assert str(AGENT) not in str(data)
    assert "retain text for inspection" in str(data)
    assert "Atlas" not in str(run.metadata_json)
    assert "retain text" not in str(run.metadata_json)
    call = CALL
    kind = "agent"
    if case == "wrong_call":
        call = "other_call"
    if case == "wrong_kind":
        kind = "conversation"
    if case == "other_run":
        run.id = uuid4()
    if case == "renamed":
        data["items"][0]["name"] = "Other"
    if case == "address":
        data["items"][0]["url"] = f"/agents/{AGENT}"
    if case == "swapped":
        assert run.metadata_json
        run.metadata_json["moldy_directory_links"][0]["targets"][0]["agent_id"] = str(uuid4())
    if case == "missing":
        run.metadata_json = {}
    if case in ("fallback", "fallback_other_call"):
        if case == "fallback_other_call":
            call = "unrecorded"
        data.pop("links_in_app")
        data["items"][0]["url"] = f"/agents/{AGENT}"
    if case == "duplicate":
        assert run.metadata_json
        run.metadata_json["moldy_directory_links"] *= 2
    message = ToolMessage(name=NAME, id="reply", tool_call_id=call, content=json.dumps(data))
    assert [x.agent_id for x in _read_links(message, kind, run)] == (
        [AGENT] if case == "original" else []
    )


def test_same_web_scope_only_and_bounded_storage():
    from uuid import uuid4

    run = ConversationRun(id=uuid4(), tenant_id=TEST_TENANT_ID)
    for kind in ("agent", "selected"):
        assert str(AGENT) not in str(projected(run, kind, explicit=True))
        assert not run.metadata_json
    for i in range(24):
        projected(run, call=f"directory-{i}")
    assert run.metadata_json
    assert len(run.metadata_json["moldy_directory_links"]) == 16
    previous = run.metadata_json.copy()
    projected(run, call="directory-23")
    assert run.metadata_json == previous
    run.tenant_id = uuid4()
    with pytest.raises(GateRejected):
        projected(run)


def test_selection_revision_and_multiple_choice_guidance():
    from uuid import uuid4

    from app.agent_runtime.moldy_platform import ReadRequest, reference_result

    run = ConversationRun(id=uuid4(), tenant_id=TEST_TENANT_ID)
    item = {
        "kind": "agent",
        "id": str(AGENT),
        "url": f"/agents/{AGENT}",
        "position": 1,
        "label": "Atlas",
        "revision": "2026-12-20T00:00:00+00:00",
    }
    result = projected(run, "selected", items=[item])
    assert result["items"] == [
        {"kind": "agent", "position": 1, "label": "Atlas", "revision": item["revision"]}
    ]
    assert not run.metadata_json
    choices = reference_result(ReadRequest(kind="agent"), projected(run, more=True))
    assert "ask" in choices["search_hint"] and "choose" in choices["search_hint"]
    assert "](url)" not in choices["search_hint"]
