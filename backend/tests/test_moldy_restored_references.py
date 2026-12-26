from datetime import UTC, datetime
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select

from app.feature_settings import CHAT_PAST_CONVERSATIONS, MOLDY_MAIN, with_feature
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext
from app.models.organization import Organization, Tenant
from app.models.skill import AgentSkillLink
from app.services import chat_resource_context as sources
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_run_integration import dispatch_capture as dispatch_capture
from tests.test_chat_resource_context_support import (
    context_command,
    input_for_command,
    seed_context_attachment,
)
from tests.test_moldy_links import URL, decide, install_memo
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_returned_turns import Archive, config


@pytest.fixture(autouse=True)
async def reference_setup(db, client, configured, tmp_path, monkeypatch, request):
    for scope in (
        await db.get_one(Organization, TEST_ORG_ID),
        await db.get_one(Tenant, TEST_TENANT_ID),
    ):
        scope.settings = with_feature(
            scope.settings, CHAT_PAST_CONVERSATIONS, getattr(request, "param", True)
        )
    await db.commit()
    return await install_memo(db, client, monkeypatch, tmp_path)


@pytest.fixture
def public_run_id() -> str:
    """Mirror newWebCommandId in frontend/src/lib/ag-ui/web-command-id.ts."""
    return "moldy-" + uuid4().hex.translate(str.maketrans("0123456789abcdef", "bcdfghjklmnpqrtv"))


@pytest.fixture
async def mixed(
    db,
    client,
    reference_setup,
    public_run_id,
    main_run,
    detached_reader,
    dispatch_capture,
    tmp_path,
    monkeypatch,
    request,
):
    from dataclasses import replace

    from tests.conftest import override_get_current_user
    from tests.test_conversation_inbox import OWNER

    monkeypatch.setattr(
        "app.services.ag_ui_read_access.authenticated_actor",
        AsyncMock(
            return_value=replace(
                await override_get_current_user(), is_super_user=OWNER.is_super_user
            )
        ),
    )
    cid = UUID(main_run["conversation_id"])
    sid, item = reference_setup
    body = {
        "conversation_id": str(cid),
        "main": main_run["main"],
        "kind": "skill",
        "request_id": str(uuid4()),
        "revision": item["revision"],
        "target_id": sid,
        "operation": "review",
    }
    approval = await decide(client, body)
    assert (await client.post(URL, json=approval)).status_code == 200
    owner = {
        "user_id": TEST_USER_ID,
        "org_id": TEST_ORG_ID,
        "tenant_id": TEST_TENANT_ID,
        "agent_id": (await db.get_one(Conversation, cid)).agent_id,
    }
    source = Conversation(
        **owner,
        last_activity_at=datetime.now(UTC),
        title=getattr(request, "param", "수국 관찰 달력"),
        agent_name_snapshot="연구원",
    )
    db.add(source)
    await db.flush()
    file = await seed_context_attachment(db, source.id, tmp_path)
    file.filename = "springnotes.txt"
    artifact = ConversationArtifact(
        **owner,
        conversation_id=source.id,
        assistant_msg_id=str(uuid4()),
        logical_path="report.txt",
        display_name="latest.txt",
        mime_type="text/plain",
        artifact_kind="document",
        size_bytes=3,
        sha256=sha256(b"new").hexdigest(),
        status="ready",
    )
    db.add(artifact)
    await db.flush()
    versions = []
    for i, name in enumerate(["old", "new"], 1):
        (tmp_path / name).write_text(name)
        versions.append(
            ArtifactVersion(
                artifact_id=artifact.id,
                version_number=i,
                object_key=name,
                original_filename=f"{name}.txt",
                size_bytes=3,
                sha256=sha256(name.encode()).hexdigest(),
            )
        )
    db.add_all(versions)
    await db.flush()
    artifact.current_version_id = versions[1].id
    uploads = tmp_path / "separate"
    uploads.mkdir()
    separate = await seed_context_attachment(db, cid, uploads)
    separate.filename = "summernotes.txt"
    separate.message_id = None
    await db.commit()
    monkeypatch.setattr(
        sources, "get_artifact_storage_backend", lambda: LocalArtifactStorageBackend(tmp_path)
    )
    monkeypatch.setattr(
        sources,
        "_conversation_transcript",
        AsyncMock(return_value=sources.ConversationTranscript("private transcript", None, False)),
    )
    body = context_command(cid, file.id, public_run_id)
    options = body["forwardedProps"]["moldy"]
    options["main"] = main_run["main"]
    options["attachmentIds"] = [str(separate.id)]
    options["resourceContext"]["resources"].extend(
        [
            {"kind": "artifact", "id": str(artifact.id), "version_id": str(versions[0].id)},
            {"kind": "conversation", "id": str(source.id)},
            {"kind": "skill", "id": sid},
        ]
    )
    response = await client.post(f"/api/conversations/{cid}/ag-ui/runs", json=body)
    assert response.status_code == 200, response.text
    q = await input_for_command(db, cid, body["runId"])
    assert q.status == "claimed" and q.attachment_ids == [str(separate.id)]
    run = await db.get_one(ConversationRun, q.run_id)
    if run.status == "queued":
        await transition_run(db, run, "running", worker_instance_id="test-owner")
    await transition_run(db, run, "completed")
    await db.commit()
    a = Archive(cid, run.id)
    a.msgs = [
        HumanMessage(id="unlinked-question", content="use context"),
        HumanMessage(id=str(q.id), content="use context"),
        AIMessage(id="example-answer", content="done"),
    ]
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: a)
    return a, q, file, artifact, source


async def labels(client, a, q, path="snapshot?display=true"):
    reply = await client.get(f"/api/conversations/{a.cid}/ag-ui/{path}")
    assert reply.status_code == 200, reply.text
    assert all(
        word not in reply.text
        for word in ["private transcript", "한글 메모", "shown label", "enqueue snapshot"]
    )
    data = reply.json()
    links = data.get("history", data)["messageLinks"]
    assert all("referenceLabels" not in link for link in links if link["messageId"] != str(q.id))
    return next(link for link in links if link["messageId"] == str(q.id)).get("referenceLabels", [])


async def test_main_mixed_reference_restoration(db, client, mixed):
    a, q, file, artifact, source = mixed
    expected = [
        {"kind": "file", "label": "springnotes.txt"},
        {"kind": "artifact", "label": "old.txt", "version": 1},
        {"kind": "conversation", "label": "수국 관찰 달력"},
        {"kind": "skill", "label": "memo"},
    ]
    for path in ("snapshot?display=true", "history-page"):
        assert await labels(client, a, q, path) == expected
    assert not await labels(client, a, q, "snapshot")
    await db.delete((await db.scalars(select(AgentSkillLink))).one())
    artifact.status = "failed"
    await db.commit()
    assert await labels(client, a, q) == [expected[0], expected[2]]
    await db.delete(file)
    source.title = "다른 제목"
    await db.commit()
    assert not await labels(client, a, q)


@pytest.mark.parametrize("case", ["generation", "branch", "off", "inactive", "origin"])
async def test_main_scoped_to_current_root(db, client, mixed, case):
    a, q, *_ = mixed
    assert len(await labels(client, a, q)) == 4
    current = (await db.scalars(select(MoldyContext))).one()
    if case == "branch":
        current.context_revision += 1
    elif case == "generation":
        current.main_generation += 1
    elif case == "off":
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    elif case == "inactive":
        current.active = False
    else:
        run = await db.get_one(ConversationRun, q.run_id)
        run.metadata_json = {}
    await db.commit()
    assert not await labels(client, a, q)


async def test_reprotect_names_and_honor_disabled_history(db, client, mixed):
    from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY as KEY

    a, q, file, artifact, source = mixed
    assert len(await labels(client, a, q)) == 4
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    file.filename = "https://private.example.test/demo"
    old = (
        await db.scalars(
            select(ArtifactVersion).filter_by(artifact_id=artifact.id, version_number=1)
        )
    ).one()
    old.original_filename = "client@example.org"
    raw = q.input_payload[KEY]
    resources = raw["resources"]
    q.input_payload = {
        **q.input_payload,
        KEY: {
            **raw,
            "resources": [
                {**resources[0], "resolved_label": file.filename},
                {**resources[1], "resolved_label": old.original_filename},
                *resources[2:],
            ],
        },
    }
    await db.commit()
    await config(db, "redact")
    assert await labels(client, a, q) == [{"kind": "skill", "label": "memo"}]


async def test_changed_branch_during_display_is_not_returned(db, client, mixed, monkeypatch):
    from app.services import ag_ui_reference_labels as service

    a, q, *_ = mixed
    original = service.load_skill_source

    async def change(*args, **kwargs):
        result = await original(*args, **kwargs)
        current = (await db.scalars(select(MoldyContext))).one()
        current.context_revision += 1
        await db.commit()
        return result

    monkeypatch.setattr(service, "load_skill_source", change)
    assert not await labels(client, a, q)


async def test_repeated_turns_do_not_repeat_queries_or_skill_authorization(db, mixed):
    from sqlalchemy import event

    from app.schemas.chat_resource_context import (
        INTERNAL_RESOURCE_CONTEXT_KEY,
        FrozenChatResourceContext,
    )
    from app.services.ag_ui_reference_labels import _current_names
    from app.services.chat_resource_context_sources import ResourceContextScope
    from tests.test_conversation_inbox import OWNER

    _, q, *_ = mixed
    scope = ResourceContextScope(OWNER, q.agent_id, q.conversation_id)
    frozen = FrozenChatResourceContext.model_validate(
        q.input_payload[INTERNAL_RESOURCE_CONTEXT_KEY]
    )
    engine = db.get_bind()

    async def count(times):
        statements = []

        def record(*args):
            statements.append(args[2])

        event.listen(engine, "before_cursor_execute", record)
        try:
            rows = [
                label
                async for _, _, label in _current_names(
                    db, scope, {uuid4(): frozen for _ in range(times)}
                )
            ]
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(rows) == times * 4
        return len(statements)

    once = await count(1)
    assert 0 < await count(32) <= once


@pytest.mark.parametrize("reference_setup", [None], indirect=True)
async def test_explicit_chat_title_when_automatic_history_is_default_off(
    db, client, mixed, monkeypatch
):
    from app.feature_settings import effective_setting
    from tests.test_conversation_inbox import OWNER

    a, q, _, _, source = mixed
    decision = await effective_setting(db, CHAT_PAST_CONVERSATIONS, OWNER)
    assert decision.value is False and decision.source == "default"
    transcript = AsyncMock(
        side_effect=AssertionError("restoring a title must not read a transcript")
    )
    monkeypatch.setattr(sources, "_conversation_transcript", transcript)
    queued = await client.get(f"/api/conversations/{a.cid}/run-inputs")
    assert queued.status_code == 200
    item = next(row for row in queued.json()["items"] if row["id"] == str(q.id))
    assert [r["kind"] for r in item["resource_context"]] == [
        "file",
        "artifact",
        "conversation",
        "skill",
    ]
    assert item["attachment_ids"] == q.attachment_ids
    assert "private transcript" not in queued.text
    for path in ("snapshot?display=true", "history-page"):
        result = await labels(client, a, q, path)
        assert [r["kind"] for r in result] == ["file", "artifact", "conversation", "skill"]
        assert result[2] == {"kind": "conversation", "label": source.title}
    assert await effective_setting(db, CHAT_PAST_CONVERSATIONS, OWNER) == decision
    transcript.assert_not_awaited()


@pytest.mark.parametrize("reference_setup", [None], indirect=True)
@pytest.mark.parametrize("layer", ["company", "organization", "user"])
async def test_explicit_opt_out_wins_even_under_company_default(db, client, mixed, layer):
    from app.models.user import User

    a, q, _, _, source = mixed
    user = await db.get_one(User, TEST_USER_ID)
    org = await db.get_one(Organization, TEST_ORG_ID)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    original = await labels(client, a, q)
    assert len(original) == 4
    for value in (False, None):
        if layer == "user":
            prefs = dict(user.preferences or {})
            if value is None:
                prefs.pop(CHAT_PAST_CONVERSATIONS)
            else:
                prefs[CHAT_PAST_CONVERSATIONS] = value
            user.preferences = prefs
        else:
            scope = org if layer == "organization" else tenant
            scope.settings = with_feature(scope.settings, CHAT_PAST_CONVERSATIONS, value)
        await db.commit()
        expected = (
            original
            if value is None
            else [item for item in original if item["kind"] != "conversation"]
        )
        assert await labels(client, a, q) == expected
    source.agent_lifecycle_state = "archived"
    await db.commit()
    assert [r["kind"] for r in await labels(client, a, q)] == ["skill"]


async def test_opt_out_during_reference_resolution(db, client, mixed, monkeypatch):
    from app.models.user import User
    from app.services import ag_ui_reference_labels as service

    a, q, *_ = mixed
    original = service.load_skill_source

    async def switch(*args, **kwargs):
        result = await original(*args, **kwargs)
        user = await db.get_one(User, TEST_USER_ID)
        user.preferences = {**(user.preferences or {}), CHAT_PAST_CONVERSATIONS: False}
        await db.commit()
        return result

    monkeypatch.setattr(service, "load_skill_source", switch)
    assert [item["kind"] for item in await labels(client, a, q)] == ["file", "artifact", "skill"]


@pytest.mark.parametrize("reference_setup", [None], indirect=True)
@pytest.mark.parametrize("mixed", ["수국" * 18 + "꽃..."], indirect=True)
async def test_default_title_is_rechecked_when_protection_changes(db, client, mixed):
    a, q, _, _, source = mixed
    assert {"kind": "conversation", "label": source.title} in await labels(client, a, q)
    await config(db, "redact")
    assert [r["kind"] for r in await labels(client, a, q)] == ["file", "artifact", "skill"]


@pytest.mark.parametrize("reference_setup", [None], indirect=True)
async def test_archived_source_during_title_protection_is_not_returned(
    db, client, mixed, monkeypatch
):
    from app.conversation_gate.metadata import VisibleTitles

    a, q, _, _, source = mixed
    original = VisibleTitles.title

    async def archive(self, raw):
        result = await original(self, raw)
        if raw == source.title:
            source.agent_lifecycle_state = "archived"
            await db.commit()
        return result

    monkeypatch.setattr(VisibleTitles, "title", archive)
    assert [item["kind"] for item in await labels(client, a, q)] == ["skill"]


@pytest.mark.parametrize(
    ("public_run_id", "readable"),
    [
        pytest.param("19e83660-b89f-4722-a193-160d92cc5ca1", True, id="postal-code"),
        pytest.param("9797b220-9cc8-42f6-b14d-17185343bd21", True, id="phone"),
        pytest.param("deadcafe-abcd-5bad-8fac-a01012345678", False, id="named"),
        pytest.param("run-01012345678", False, id="typed-phone"),
        pytest.param("fixture.privacy@example.org", False, id="typed-email"),
    ],
)
async def test_client_run_id_remains_protected_after_policy_change(
    db, client, mixed, public_run_id: str, readable: bool
):
    archive, queued, *_ = mixed
    assert len(await labels(client, archive, queued)) == 4
    await config(db, "mask")
    shown = await client.get(f"/api/conversations/{archive.cid}/ag-ui/snapshot?display=true")
    if readable:
        assert shown.status_code == 200
        return
    assert shown.status_code == 422
    assert shown.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
    assert public_run_id not in shown.text and "수국" not in shown.text


@pytest.mark.parametrize(
    ("ident", "readable"),
    [
        ("71fb2734-0339-4196-80b0-150aa509c700", True),
        ("deadcafe-abcd-5bad-8fac-a01012345678", False),
        ("user-01012345678", False),
        ("fixture.privacy@example.org", False),
    ],
)
async def test_unbound_identifier_remains_subject_to_current_protection(
    db, client, mixed, ident: str, readable: bool
):
    a, q, *_ = mixed
    await config(db, "redact")
    before = await labels(client, a, q)
    assert len(before) == 4
    original = a.msgs[0].id
    a.msgs[0].id = ident
    shown = await client.get(f"/api/conversations/{a.cid}/ag-ui/snapshot?display=true")
    if readable:
        assert shown.status_code == 200
    else:
        assert shown.status_code == 422
        assert shown.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
        assert ident not in shown.text
        assert "수국" not in shown.text and "private transcript" not in shown.text
    a.msgs[0].id = original
    assert await labels(client, a, q) == before


@pytest.mark.parametrize("kind", ["agent", "conversation"])
@pytest.mark.parametrize("separate_links", [False, True])
async def test_private_candidate_links_follow_authorized_display_names(
    db, client, mixed, configured, kind, monkeypatch, separate_links
):
    import json

    from langchain_core.messages import ToolMessage

    from app.agent_runtime.ag_ui_v1_issuance import public_tool_result_id
    from app.agent_runtime.moldy_platform import NAME
    from tests.conftest import make_agent

    archive, queued, *_ = mixed
    await config(db, "mask")
    agent = await make_agent(db, name="Atlas", model_id=configured, runtime_policy={"version": 1})
    source = Conversation(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_id=agent.id,
        title="Fleet meeting",
        last_activity_at=datetime.now(UTC),
        agent_name_snapshot=agent.name,
    )
    db.add(source)
    await db.commit()
    url = f"/agents/{agent.id}"
    dest = f"{url}/conversations/{source.id}"
    data = (
        {"kind": kind, "name": agent.name, "url": url, "description": "internal response detail"}
        if kind == "agent"
        else {
            "kind": kind,
            "name": source.title,
            "url": dest,
            "agent_name": agent.name,
            "agent_url": url,
        }
    )
    call_id = "call_private_directory"
    lookup = AIMessage(
        id="agent-lookup",
        content="",
        tool_calls=[
            {"name": NAME, "id": call_id, "args": {"kind": kind, "query": "private search phrase"}}
        ],
    )
    payload = {"reference_only": True, "items": [data], "more": False}
    if separate_links:
        from app.conversation_gate.policy import current_web_ingress_policy
        from app.conversation_gate.private_inputs import tool_scope
        from app.services.moldy_directory_links import for_model

        run = await db.get_one(ConversationRun, UUID(archive.rid))
        policy = await current_web_ingress_policy(db, TEST_TENANT_ID)
        with tool_scope(policy, None, call_id):
            payload = for_model(run, kind, payload)
        await db.commit()
        assert payload.get("links_in_app") and url not in str(payload)
    result = ToolMessage(
        name=NAME,
        id=public_tool_result_id(call_id),
        tool_call_id=call_id,
        content=json.dumps(payload),
    )
    answer = AIMessage(id="atlas-answer", content="Atlas handled this request.")
    archive.msgs[-1:] = [lookup, result, answer]

    async def shown():
        reply = await client.get(f"/api/conversations/{archive.cid}/ag-ui/snapshot?display=true")
        assert reply.status_code == 200, reply.text
        assert "moldy_directory_links" not in reply.text
        assert "private search phrase" not in reply.text
        assert "internal response detail" not in reply.text
        body = reply.json()
        assert all(not item.get("content") for item in body["messages"] if item["role"] == "tool")
        links = body["messageLinks"]
        assert all("agentResults" not in link for link in links if link["messageId"] != answer.id)
        return next(link for link in links if link["messageId"] == answer.id).get(
            "agentResults", []
        )

    expected = {"name": "Atlas", "agentId": str(agent.id)}
    if kind == "conversation":
        expected["conversationId"] = str(source.id)
    assert await shown() == [expected]
    answer.content = "Someone handled this request."
    assert await shown() == []
    answer.content = "Atlas handled this request."
    result.tool_call_id = "unrelated"
    assert await shown() == []
    result.tool_call_id = call_id
    with monkeypatch.context() as restricted:
        restricted.setattr(
            "app.services.agent_access_views.search_entries", AsyncMock(return_value=[])
        )
        assert await shown() == []
    assert await shown() == [expected]
    prior = result.content
    result.content = json.dumps(
        {"reference_only": True, "items": [{**data, "url": "https://example.invalid/"}]}
    )
    assert await shown() == []
    result.content = prior
    answer.content = "[이름] handled this request."
    assert await shown() == []
    answer.content = "Atlas handled this request."
    assert await shown() == [expected]
    if kind == "conversation":
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    else:
        agent.archived_at = datetime.now(UTC)
    await db.commit()
    assert await shown() == []


@pytest.mark.parametrize("protect", [False, True])
async def test_agent_receipt_matches_answer_input_and_current_visibility(
    db, client, mixed, configured, monkeypatch, protect
):
    from app.agent_runtime.moldy_platform import NAME
    from app.models.moldy import MoldyStep
    from app.schemas.moldy import MainContext
    from app.schemas.moldy_selection import ComposerRefs
    from app.services.moldy_selections import bind
    from tests.conftest import make_agent
    from tests.test_conversation_inbox import OWNER

    archive, queued, *_ = mixed
    if protect:
        await config(db, "mask")
    first = await make_agent(db, name="Atlas", model_id=configured, runtime_policy={"version": 1})
    other = await make_agent(db, name="Atlas", model_id=configured, runtime_policy={"version": 1})
    await db.commit()
    run = await db.get_one(ConversationRun, queued.run_id)
    current = MainContext.model_validate(run.metadata_json[NAME])
    ref = ComposerRefs.model_validate(
        {
            "version": 1,
            "bindings": [
                {
                    "key": "p",
                    "kind": "agent",
                    "id": str(first.id),
                    "revision": first.updated_at.isoformat(),
                }
            ],
            "segments": [{"ref": "p", "display": "@Atlas"}, {"text": " show the agent link"}],
        }
    )
    await bind(db, OWNER, queued, current, ref, None)
    run.metadata_json = {**run.metadata_json, "moldy_selection_input": str(queued.id)}
    await db.commit()
    archive.msgs[-2].content = "@Atlas show the agent link"
    answer = archive.msgs[-1]
    answer.content = f"Atlas `/agents/{first.id}`"

    async def shown():
        response = await client.get(f"/api/conversations/{archive.cid}/ag-ui/snapshot?display=true")
        assert response.status_code == 200, response.text
        links = response.json()["messageLinks"]
        assert all("agentResults" not in x for x in links if x["messageId"] != answer.id)
        return next(x for x in links if x["messageId"] == answer.id).get("agentResults", [])

    expected = [{"name": "Atlas", "agentId": str(first.id)}]
    assert await shown() == expected
    answer.content = "No matching name."
    assert await shown() == []
    answer.content = f"Atlas `/agents/{other.id}`"
    assert all(x["agentId"] != str(other.id) for x in await shown())
    answer.content = f"Atlas `/agents/{first.id}`"
    with monkeypatch.context() as restricted:
        restricted.setattr(
            "app.services.agent_access_views.search_entries", AsyncMock(return_value=[])
        )
        assert await shown() == []
    run.metadata_json = {**run.metadata_json, "moldy_selection_input": str(uuid4())}
    await db.commit()
    assert await shown() == []
    run.metadata_json = {**run.metadata_json, "moldy_selection_input": str(queued.id)}
    await db.commit()
    assert await shown() == expected
    step = (await db.scalars(select(MoldyStep).where(MoldyStep.args_ref == queued.id))).one()
    step.source_ref = other.id
    await db.commit()
    assert await shown() == []
    step.source_ref = first.id
    await db.commit()
    assert await shown() == expected
    with monkeypatch.context() as changed:
        from app.services.agent_access_views import AgentSearchEntry

        changed.setattr(
            "app.services.agent_access_views.search_entries",
            AsyncMock(
                return_value=[
                    AgentSearchEntry(
                        first.id, first.name, None, datetime(1990, 1, 1, tzinfo=UTC), None
                    )
                ]
            ),
        )
        assert await shown() == []
    first.archived_at = datetime.now(UTC)
    await db.commit()
    assert await shown() == []
