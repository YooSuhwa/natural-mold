"""A masked chat and a recipient-bound tool invocation have distinct inputs."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from email import message_from_bytes
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import tool_factory
from app.agent_runtime.mcp_auth_context import McpAuthContext
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.authz.org_context import OrgContext
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.policy import GatePolicy
from app.mcp import sdk
from app.mcp.decisions import DecisionContext
from tests.mcp_http_fixture import serve
from tests.test_conversation_gate_model import EMAIL, _build_agent, _config, _RecordingModel


@pytest.fixture
def directory() -> Iterator[tuple[str, list[str]]]:
    seen: list[str] = []
    server = FastMCP("directory")

    @server.tool
    def search_contacts(query: str) -> dict[str, str]:
        seen.append(query)
        return {"query": query, "match": "response@example.org"}

    @server.tool
    def lookup_order(details: dict[str, list[str]]) -> dict[str, str]:
        seen.append(details["references"][0])
        return {"match": seen[-1]}

    with serve(server) as (url, _log):
        yield url, seen


@pytest.mark.parametrize(
    ("mail", "reuse", "order"),
    [
        (True, False, False),
        (False, False, False),
        (True, True, False),
        (False, True, False),
        (False, True, True),
    ],
)
@pytest.mark.parametrize("reject", [False, True])
async def test_real_protected_transport(
    monkeypatch: pytest.MonkeyPatch,
    mail: bool,
    reuse: bool,
    order: bool,
    reject: bool,
    directory: tuple[str, list[str]],
) -> None:
    url, seen = directory
    actual = "approved@example.org" if mail else "010-7834-5601"

    async def send(**opts: Any) -> httpx.Response:
        message = message_from_bytes(base64.urlsafe_b64decode(opts["json"]["raw"]))
        seen.append(message["to"])
        assert message["subject"] == "sample"
        return httpx.Response(
            200, json={"id": "sent", "threadId": actual}, request=httpx.Request("POST", opts["url"])
        )

    if mail:
        from types import SimpleNamespace

        monkeypatch.setattr(
            tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=send)
        )
        selected = tool_factory.create_tool_for_runtime(
            {
                "name": "mail",
                "definition_key": "gmail_send",
                "tool_id": str(uuid4()),
                "credential_destination": {"allowed_hosts": ["gmail.googleapis.com"]},
                "credentials": {"access_token": "dummy"},
                "parameters": {"subject": "sample", "body": "sample body"},
            }
        )
        assert selected
        args = {"to": EMAIL}
    else:
        cfg = {
            "tenant_id": str(uuid4()),
            "mcp_tool_id": str(uuid4()),
            "mcp_server_id": str(uuid4()),
            "mcp_server_name": "Directory",
            "mcp_server_url": url,
            "mcp_tool_name": "lookup_order" if order else "search_contacts",
        }

        def transport() -> Any:
            return sdk.http_transport("streamable_http", url)

        _, definitions = await sdk.discover(transport())
        definition = next(d for d in definitions if d.name == cfg["mcp_tool_name"])
        original = sdk.as_langchain_tool(definition, transport)
        selected = MCPToolWithRetry(
            original,
            auth_context=McpAuthContext.from_config(cfg),
            decision_context=DecisionContext.from_config(cfg, risk_level="read", gateway=False),
        )

        async def allow(*a: Any, **kw: Any) -> None:
            return None

        monkeypatch.setattr(MCPToolWithRetry, "_server_stopped", allow)
        monkeypatch.setattr(MCPToolWithRetry, "_refused", allow)
        monkeypatch.setattr("app.mcp.decisions.record", allow)
        args = {"query": actual}
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    human = HumanMessage(content="test", id="test")
    scope = OrgContext(uuid4(), policy.tenant_id, uuid4())
    if reuse:
        from app.conversation_gate.ingress import inspect_with_observations
        from app.conversation_gate.tool_tickets import capture_turn
        from app.services.ag_ui_start_input import start_message_id

        conversation = uuid4()
        mid = start_message_id(conversation, "run", "test", protected=True)
        with capture_turn(scope, conversation) as issued:
            marker, _ = await inspect_with_observations(policy, actual, source_id=mid)
        assert actual not in repr(issued) and issued and actual not in marker
        human = HumanMessage(content=marker, id=mid)
        args = (
            {"to": marker}
            if mail
            else ({"details": {"references": [marker]}} if order else {"query": marker})
        )
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": selected.name, "args": args, "id": "call1"}]
            ),
            AIMessage(content="ok"),
        ]
    )
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(
        model,
        [selected],
        "System",
        conversation_gate=policy,
        checkpointer=saver,
        interrupt_on={selected.name: True} if mail else None,
    )
    saver.bind_graph(graph)
    state = await graph.ainvoke({"messages": [human]}, config, durability="sync")
    if mail:
        [first] = state["__interrupt__"]
        assert not seen
        state = await graph.ainvoke(
            Command(resume={first.id: {"decisions": [{"type": "approve"}]}}),
            config,
            durability="sync",
        )
    assert not seen
    [pending] = state["__interrupt__"]
    action = pending.value["action_requests"][0]
    field = "to" if mail else "query"
    assert action["name"] == (
        "confirm_private_arguments"
        if reuse
        else "confirm_gmail_recipient"
        if mail
        else "confirm_contact_search"
    )
    assert EMAIL not in repr(action) and actual not in repr(action)
    from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
    from app.conversation_gate.private_inputs import delivery_scope, split_answer

    public = interrupt_fields(pending.value)
    assert public["reason"] == "moldy.tool_approval"
    forged = {
        **pending.value,
        "review_configs": [
            {"action_name": action["name"], "allowed_decisions": ["edit", "reject"]}
        ],
    }
    assert interrupt_fields(forged)["reason"] == "moldy.input_required"
    assert public["metadata"]["moldy"]["action_requests"][0]["args"] == action["args"]
    if reject:
        await graph.ainvoke(
            Command(resume={pending.id: {"decisions": [{"type": "reject"}]}}),
            config,
            durability="sync",
        )
        assert not seen
        return
    private = {}
    if reuse:
        assert pending.value["review_configs"][0]["allowed_decisions"] == ["approve", "reject"]
        answer = await split_answer(
            policy,
            pending.value,
            {"decisions": [{"type": "approve"}]},
            private,
            tickets=issued[0],
            context=scope,
            conversation_id=conversation,
        )
    else:
        answer = await split_answer(
            policy,
            pending.value,
            {
                "decisions": [
                    {
                        "type": "edit",
                        "edited_action": {
                            "name": action["name"],
                            "args": {**action["args"], field: actual},
                        },
                    }
                ]
            },
            private,
        )
    assert actual not in repr(answer)
    with delivery_scope(private):
        state = await graph.ainvoke(Command(resume={pending.id: answer}), config, durability="sync")
    assert not private
    assert seen == [actual]
    assert state["messages"][-1].content == "ok"
    assert ("sent" if mail else "match") in repr(model.seen[-1])
    for secret in [EMAIL, actual, "response@example.org"]:
        assert secret not in repr((state, upstream.writes, upstream.blobs, model.seen))


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
@pytest.mark.parametrize("reuse", [False, True])
async def test_verified_edit_survives_encrypted_worker_handoff(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, reuse: bool
) -> None:
    from dataclasses import replace

    from sqlalchemy import select
    from starlette.requests import Request

    from app.conversation_gate.policy import current_web_ingress_policy
    from app.guardrails.pinning import ADMISSION_METADATA_KEY
    from app.models.ag_ui_command_receipt import AgUiCommandReceipt
    from app.models.conversation_run import ConversationRun
    from app.security.ag_ui_delivery_envelope import (
        DeliveryIdentity,
        InvalidDelivery,
        open_delivery,
    )
    from app.services import ag_ui_delivery_resume, ag_ui_resume
    from app.services.ag_ui_accept_resume import accept_resume
    from app.services.ag_ui_commands import find_or_reserve
    from app.services.ag_ui_delivery_scope import clear_private_delivery
    from tests.conftest import override_get_current_user
    from tests.test_ag_ui_delivery_resume import _cfg
    from tests.test_ag_ui_resume import CHECKPOINT, FIRST, _pending, _resolved, _slot

    name = "confirm_gmail_recipient"
    args = {"to": "[이메일]", "subject": "test", "body": "reviewed"}
    pending = {
        "action_requests": [{"name": name, "args": args}],
        "review_configs": [
            {
                "action_name": name,
                "allowed_decisions": ["edit", "reject"],
                "private_binding": "g" * 64,
            }
        ],
    }
    from app.conversation_gate.ingress import inspect_with_observations
    from app.conversation_gate.tool_tickets import capture_turn, source_key

    mid = str(uuid4())
    if reuse:
        name = "confirm_private_arguments"
        pending = {
            "action_requests": [
                {"name": name, "args": {"destination": "directory", "arguments": "[이메일]#1"}}
            ],
            "review_configs": [
                {
                    "action_name": name,
                    "allowed_decisions": ["approve", "reject"],
                    "private_binding": "g" * 64,
                    "private_source": source_key(mid),
                    "private_labels": ["[이메일]#1"],
                }
            ],
        }
    waiting = await _pending(db, monkeypatch, _slot(FIRST, pending), recorded=False)
    context = waiting.context
    conv = waiting.conversation
    from app.approvals import service
    from app.schemas.conversation_scope import ConversationPolicyTarget
    from app.services.conversation_runtime_policy import (
        copy_snapshot_to_run,
        ensure_conversation_runtime_policy,
    )

    _, _, snapshot = await ensure_conversation_runtime_policy(
        db, ConversationPolicyTarget(conversation_id=conv.id, context=context)
    )
    copy_snapshot_to_run(waiting.parent, snapshot)
    await db.flush()
    [waiting.rows[FIRST]] = await service.record_pending(
        db, waiting.parent, [service.PendingInterrupt(FIRST, pending)], origin=service.RunOrigin()
    )
    policy = await current_web_ingress_policy(db, context.tenant_id)
    assert policy.mode == "enforce"
    waiting.parent.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    await db.commit()
    entry = _resolved(
        FIRST, {"type": "edit", "edited_action": {"name": name, "args": {**args, "to": EMAIL}}}
    )
    headers = []
    if reuse:
        entry = _resolved(FIRST, {"type": "approve"})
        with capture_turn(context, conv.id) as issued:
            await inspect_with_observations(policy, EMAIL, source_id=mid)
        headers = [(b"x-moldy-private-inputs", issued[0].encode())]
    admission = await find_or_reserve(db, context, conv.id, "approval", "a" * 64)
    result = await accept_resume(
        db,
        context=context,
        conversation=conv,
        user=await override_get_current_user(),
        request=Request({"type": "http", "method": "POST", "path": "/", "headers": headers}),
        entries=[entry],
        admission=admission,
    )
    await db.commit()
    row = await db.scalar(
        select(AgUiCommandReceipt).where(AgUiCommandReceipt.run_id == result.run_id)
    )
    child = await db.get(ConversationRun, result.run_id)
    assert row and child
    await db.refresh(row, ["delivery_encrypted"])
    assert row.delivery_encrypted
    assert EMAIL not in repr((row.__dict__, child.metadata_json, waiting.rows[FIRST].__dict__))
    binding = DeliveryIdentity(
        context.tenant_id,
        context.org_id,
        context.user_id,
        conv.id,
        "approval",
        child.id,
        "resume",
        waiting.parent.id,
        CHECKPOINT,
    )
    for change in (
        {"user_id": uuid4()},
        {"tenant_id": uuid4()},
        {"org_id": uuid4()},
        {"run_id": uuid4()},
        {"checkpoint_id": "stale"},
    ):
        with pytest.raises(InvalidDelivery):
            await open_delivery(db, replace(binding, **change), row.delivery_encrypted)
    payload = await open_delivery(db, binding, row.delivery_encrypted)
    assert isinstance(payload, dict) and EMAIL in repr(payload["privateInputs"])
    assert EMAIL not in repr(payload["response"])
    cfg = _cfg(conv, context)
    cfg.checkpoint_id = CHECKPOINT
    monkeypatch.setattr(
        ag_ui_delivery_resume, "read_pending_checkpoint", ag_ui_resume.read_pending_checkpoint
    )
    proof = waiting.rows[FIRST]
    await db.refresh(proof)
    await db.refresh(waiting.parent)
    assert (
        proof.status == ("approved" if reuse else "edited")
        and proof.channel == "chat"
        and proof.decision_no == 1
    )
    assert proof.resumed_run_id == child.id
    assert proof.subject_user_id == proof.decider_user_id == proof.decided_by == context.user_id
    responses = payload["response"]
    assert isinstance(responses, dict)
    edit = responses[FIRST]
    assert isinstance(edit, dict)
    assert proof.edited_args_digest == ag_ui_resume.edited_actions_digest(edit)
    assert proof.args_digest == service.args_digest(pending)
    assert proof.policy_hash == waiting.parent.runtime_policy_hash
    assert proof.policy_version == waiting.parent.runtime_policy_version
    response = await ag_ui_delivery_resume.prepare_resume_delivery(
        db,
        run=child,
        conversation=conv,
        context=context,
        cfg=cfg,
        checkpoint_id=CHECKPOINT,
        payload=payload,
    )
    assert response == payload["response"]
    await clear_private_delivery(db, child)
    await db.refresh(row, ["delivery_encrypted"])
    assert row.delivery_encrypted is None


@pytest.mark.parametrize(
    "failure",
    [
        "changed_args",
        "wrong_call",
        "other_company",
        "other_tool",
        "missing",
        "replay",
        "policy",
        "tool_block",
        "newline",
        "placeholder",
        "auto",
        "wrong_recipient",
    ],
)
async def test_recipient_scope_fails_closed(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from app.conversation_gate import private_inputs as private
    from app.conversation_gate.decisions import GateRejected
    from app.guardrails.middleware import Guard
    from app.guardrails.rules import Rule, RuleSet

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    values: private.PrivateInputs = {}
    params = {"to": "[이메일]", "body": "sample", "subject": "subject"}
    prompt = {}
    answer = {}

    def review(value: dict[str, Any]) -> dict[str, Any]:
        prompt.update(value)
        return answer or {"decisions": [{"type": "reject"}]}

    monkeypatch.setattr(private, "interrupt", review)
    with private.tool_scope(policy, None, "call"):
        assert await private.gmail_recipient("mail", "cred", params) is None
    edited = {**params, "to": EMAIL}
    if failure == "changed_args":
        edited["body"] = "changed"
    if failure == "newline":
        edited["to"] = EMAIL + "\nBcc: hidden@example.org"
    if failure == "placeholder":
        edited["to"] = "[이메일]"
    if failure == "wrong_recipient":
        edited["to"] = "a..b@example.org"
    if failure == "policy":
        policy = replace(policy, action="block")
    decision = {
        "type": "edit",
        "edited_action": {"name": "confirm_gmail_recipient", "args": edited},
    }
    if failure == "auto":
        decision = {"type": "approve"}
    if failure in {"changed_args", "newline", "placeholder", "wrong_recipient", "policy", "auto"}:
        with pytest.raises(GateRejected):
            await private.split_answer(policy, prompt, {"decisions": [decision]}, values)
        assert not values
        return
    answer.update(await private.split_answer(policy, prompt, {"decisions": [decision]}, values))
    assert EMAIL not in repr(answer)
    if failure == "other_company":
        policy = replace(policy, tenant_id=uuid4())
    if failure == "missing":
        values.clear()
    guard = None
    if failure == "tool_block":
        guard = Guard(
            RuleSet(
                "test",
                1,
                (
                    Rule(
                        "email",
                        ("common",),
                        frozenset({"tool_args"}),
                        "block",
                        frozenset({"EMAIL"}),
                    ),
                ),
            ),
            policy.tenant_id,
        )
    with (
        private.delivery_scope(values),
        private.tool_scope(policy, guard, "changed" if failure == "wrong_call" else "call"),
    ):
        if failure == "replay":
            assert await private.gmail_recipient("mail", "cred", params) == EMAIL
        with pytest.raises(GateRejected):
            await private.gmail_recipient(
                "other" if failure == "other_tool" else "mail", "cred", params
            )


async def test_fixed_gmail_destination_stays_private_and_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    sent = []

    async def send(**opts: Any) -> httpx.Response:
        mime = message_from_bytes(base64.urlsafe_b64decode(opts["json"]["raw"]))
        sent.append(mime["to"])
        return httpx.Response(200, json={}, request=httpx.Request("POST", opts["url"]))

    monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=send))
    tool = tool_factory.create_tool_for_runtime(
        {
            "name": "mail",
            "definition_key": "gmail_send",
            "credential_destination": {"allowed_hosts": ["gmail.googleapis.com"]},
            "credentials": {"access_token": "dummy"},
            "parameters": {"to": EMAIL, "subject": "report", "body": "hello"},
        }
    )
    assert tool and EMAIL not in repr(tool.args)
    await tool.ainvoke({"to": "other@example.org"})
    assert sent == [EMAIL]


async def test_private_failures_do_not_echo_input(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from langchain_core.tools import ToolException

    from app.conversation_gate.private_inputs import contact_scope, tool_scope

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("echo " + EMAIL)

    monkeypatch.setattr(
        tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=broken)
    )
    tool = tool_factory.create_tool_for_runtime(
        {
            "name": "mail",
            "definition_key": "gmail_send",
            "credential_destination": {"allowed_hosts": ["gmail.googleapis.com"]},
            "credentials": {"access_token": "dummy"},
            "parameters": {},
        }
    )
    assert tool
    mail = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": tool.name,
            "id": "mail1",
            "args": {"to": EMAIL, "subject": "sample", "body": "sample"},
        }
    )
    assert mail.status == "error" and "Gmail delivery failed" in mail.content
    assert EMAIL not in str(mail)
    monkeypatch.setattr(sdk, "call_tool", broken)
    lookup = sdk.as_langchain_tool(
        sdk.ToolDefinition(
            "search_contacts",
            "Lookup",
            {"type": "object", "properties": {"query": {"type": "string"}}},
        ),
        lambda: sdk.http_transport("streamable_http", "http://127.0.0.1:1/mcp"),
    )
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    with (
        tool_scope(policy, None, "one"),
        contact_scope("search_contacts", EMAIL),
        pytest.raises(ToolException, match="Contact search failed") as search,
    ):
        await lookup.ainvoke({"query": "[이메일]"})
    assert EMAIL not in str(search.value)
    assert not isinstance(search.value, sdk.ToolAnsweredError)

    async def answered(*_args, **_kwargs):
        return sdk.CallResult(content=[], structured_content=None, meta=None, is_error=True)

    monkeypatch.setattr(sdk, "call_tool", answered)
    with (
        tool_scope(policy, None, "one"),
        contact_scope("search_contacts", EMAIL),
        pytest.raises(sdk.ToolAnsweredError, match="Contact search failed"),
    ):
        await lookup.ainvoke({"query": "[이메일]"})


async def test_private_ticket_is_scoped_and_selective(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from app.conversation_gate import tool_tickets
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.ingress import inspect_with_observations
    from app.conversation_gate.tool_tickets import capture_turn, recover, source_key

    context = OrgContext(uuid4(), uuid4(), uuid4())
    conversation = uuid4()
    mid = str(uuid4())
    source = source_key(mid)
    policy = GatePolicy(context.tenant_id, "enforce", surface="web_chat", prohibit_original=True)
    text = f"{EMAIL} and other@example.org and {EMAIL}"
    with capture_turn(context, conversation) as issued:
        safe, _ = await inspect_with_observations(policy, text, source_id=mid)
    [ticket] = issued
    assert safe == "[이메일]#1 and [이메일]#2 and [이메일]#1"
    labels = ["[이메일]#2"]
    assert recover(policy, context, conversation, ticket, source, labels) == {
        labels[0]: "other@example.org"
    }
    for field in ["org_id", "tenant_id", "user_id"]:
        with pytest.raises(GateRejected):
            recover(
                policy, replace(context, **{field: uuid4()}), conversation, ticket, source, labels
            )
    for conv, token, key, requested in [
        (uuid4(), ticket, source, labels),
        (conversation, None, source, labels),
        (conversation, ticket[:-9] + "abcdefgh", source, labels),
        (conversation, ticket, source_key(str(uuid4())), labels),
        (conversation, ticket, source, ["[이메일]#3"]),
    ]:
        with pytest.raises(GateRejected):
            recover(policy, context, conv, token, key, requested)
    with pytest.raises(GateRejected):
        recover(
            replace(policy, tenant_etag="changed"), context, conversation, ticket, source, labels
        )
    with capture_turn(context, conversation) as forged:
        masked, _ = await inspect_with_observations(policy, "[이메일]#1 " + EMAIL, source_id=mid)
    assert not forged and EMAIL not in masked
    monkeypatch.setattr(tool_tickets, "time", SimpleNamespace(time=lambda: float("inf")))
    with pytest.raises(GateRejected):
        recover(policy, context, conversation, ticket, source, labels)


@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize("search", [False, True])
async def test_prior_chat_values_for_calendar_and_builtin_search(
    monkeypatch: pytest.MonkeyPatch, search: bool, delegated: bool
) -> None:
    from types import SimpleNamespace

    from app.conversation_gate.ingress import inspect_with_observations
    from app.conversation_gate.private_inputs import delivery_scope, split_answer
    from app.conversation_gate.tool_tickets import capture_turn
    from app.services.ag_ui_start_input import start_message_id

    calls = []
    context = OrgContext(uuid4(), uuid4(), uuid4())
    conversation = uuid4()
    mid = start_message_id(conversation, "calendar", "user", protected=True)
    policy = GatePolicy(context.tenant_id, "enforce", surface="web_chat", prohibit_original=True)
    with capture_turn(context, conversation) as issued:
        safe, _ = await inspect_with_observations(
            policy, EMAIL + " and second@example.org", source_id=mid
        )
    if search:
        from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

        def search_fake(self: Any, query: str, *args: Any, **kwargs: Any) -> list[dict[str, str]]:
            calls.append(query)
            return [{"title": query, "snippet": "matched", "link": "https://example.org"}]

        monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", search_fake)
        selected = tool_factory.create_builtin_tool("builtin:web_search")
        args = {"query": "lookup [이메일]#2"}
    else:

        async def create(**opts: Any) -> httpx.Response:
            calls.append(opts["json"]["attendees"])
            return httpx.Response(
                200, json={"id": EMAIL}, request=httpx.Request("POST", opts["url"])
            )

        monkeypatch.setattr(
            tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=create)
        )
        selected = tool_factory.create_tool_for_runtime(
            {
                "definition_key": "google_calendar_event",
                "credential_destination": {"allowed_hosts": ["www.googleapis.com"]},
                "name": "meeting",
                "tool_id": str(uuid4()),
                "credentials": {"access_token": "dummy"},
            }
        )
        args = {
            "title": "meeting",
            "start_time": "tomorrow",
            "end_time": "later",
            "attendees": "[이메일]#2, [이메일]#1",
        }
    assert selected
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": selected.name, "args": args, "id": "booking"}]
            ),
            AIMessage(content="ok"),
        ]
    )
    team = {}
    if delegated:
        member = {"name": "helper", "description": "helper", "system_prompt": "help"}
        team["subagents"] = [{**member, "model": model, "tools": [selected]}]
        task = {"description": "use [이메일]#2 and [이메일]#1", "subagent_type": "helper"}
        call = {"name": "task", "args": task, "id": "delegation"}
        model = _RecordingModel(
            responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="ok")]
        )
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(
        model,
        [] if delegated else [selected],
        "System",
        conversation_gate=policy,
        checkpointer=saver,
        **team,
    )
    saver.bind_graph(graph)
    state = await graph.ainvoke(
        {
            "messages": [
                HumanMessage(content=safe, id=mid),
                HumanMessage(content="go ahead", id="followup"),
            ]
        },
        config,
        durability="sync",
    )
    [pending] = state["__interrupt__"]
    assert not calls
    private = {}
    answer = await split_answer(
        policy,
        pending.value,
        {"decisions": [{"type": "approve"}]},
        private,
        tickets=issued[0],
        context=context,
        conversation_id=conversation,
    )
    if search:
        assert EMAIL not in repr(private)
    with delivery_scope(private):
        result = await graph.ainvoke(
            Command(resume={pending.id: answer}), config, durability="sync"
        )
    assert not private
    assert calls == (
        ["lookup second@example.org"]
        if search
        else [[{"email": "second@example.org"}, {"email": EMAIL}]]
    )
    for value in [EMAIL, "second@example.org", issued[0]]:
        assert value not in repr((model.seen, upstream.writes, upstream.blobs, pending, result))


@pytest.mark.parametrize("chat", [True, False])
async def test_registry_review_binds_destination_and_uses_once(
    monkeypatch: pytest.MonkeyPatch, chat: bool
) -> None:
    from types import SimpleNamespace

    from app.conversation_gate import private_inputs as private
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.ingress import inspect_with_observations
    from app.conversation_gate.tool_tickets import capture_turn

    scope = OrgContext(uuid4(), uuid4(), uuid4())
    conv = uuid4()
    policy = GatePolicy(scope.tenant_id, "enforce", surface="web_chat", prohibit_original=True)
    mid = str(uuid4())
    with capture_turn(scope, conv) as tickets:
        marker, _ = await inspect_with_observations(policy, EMAIL, source_id=mid)
    history = [HumanMessage(content=marker, id=mid)]
    arguments = {"message": f"please contact {marker}"} if chat else {"query": marker}
    received = []
    webhook = "https://chat.googleapis.com/private-connection"

    async def post(url: str, **kwargs: Any) -> httpx.Response:
        assert url == webhook
        received.append(kwargs["json"]["text"])
        return httpx.Response(200, request=httpx.Request("POST", url))

    async def search(**kwargs: Any) -> httpx.Response:
        received.append(kwargs["params"]["q"])
        return httpx.Response(
            200, json={"items": [{"title": EMAIL}]}, request=httpx.Request("GET", kwargs["url"])
        )

    monkeypatch.setattr(
        tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=search, post=post)
    )
    cfg = {
        "definition_key": "google_chat_message" if chat else "google_search_web",
        "tool_id": str(uuid4()),
        "credential_id": str(uuid4()),
        "name": "example",
        "credentials": {"webhook_url": webhook} if chat else {"api_key": "dummy", "cse_id": "demo"},
        "credential_destination": {
            "allowed_hosts": ["chat.googleapis.com" if chat else "www.googleapis.com"]
        },
    }
    tool = tool_factory.create_tool_for_runtime(cfg)
    assert tool
    review = {}
    decision = {"decisions": [{"type": "reject"}]}

    def ask(value: dict[str, Any]) -> dict[str, Any]:
        review.update(value)
        return decision

    monkeypatch.setattr(private, "interrupt", ask)
    with private.tool_scope(policy, None, "one", history):
        await tool.ainvoke(arguments)
    assert not received and review and EMAIL not in repr(review) and webhook not in repr(review)
    assert marker in repr(review)
    values: private.PrivateInputs = {}
    decision = {"decisions": [{"type": "approve"}]}
    assert (
        await private.split_answer(
            policy,
            review,
            decision,
            values,
            context=scope,
            conversation_id=conv,
            tickets=tickets[0],
        )
        == decision
    )
    replacement = tool_factory.create_tool_for_runtime({**cfg, "credential_id": str(uuid4())})
    assert replacement
    with private.delivery_scope(values), private.tool_scope(policy, None, "one", history):
        with pytest.raises(GateRejected):
            await replacement.ainvoke(arguments)
        assert not received
        result = await tool.ainvoke(arguments)
        assert EMAIL not in str(result)
        with pytest.raises(GateRejected):
            await tool.ainvoke(arguments)
    assert not values
    assert received == [f"please contact {EMAIL}" if chat else EMAIL]
