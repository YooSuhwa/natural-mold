"""Personal history and recommendations must remain separate from a temporary tab."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import func, select

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import create_access_token, create_csrf_token
from app.config import settings
from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.login_session import LoginSession
from app.models.memory import MemoryProposal, MemoryRecallRun, MemoryRecord
from app.models.model import Model
from app.models.moldy import MoldyPrivateSession, MoldyWork
from app.models.organization import Organization, Tenant
from app.observability.conversation_privacy import private_chat_diagnostics
from app.services import moldy_private_turn as runner
from app.services.moldy_recent import recent_sessions
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_moldy_private import login as login
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_returned_turns import Archive


async def test_private_data_stays_out_of_history_memory_and_exports(
    db, raw_client, configured, main_run, login, monkeypatch, caplog
):
    client = raw_client

    def sign_in(session):
        client.cookies.clear()
        csrf = create_csrf_token(TEST_USER_ID, sid=session)
        client.cookies.set(
            settings.cookie_name_access,
            create_access_token(TEST_USER_ID, sid=session, is_super_user=False),
        )
        client.cookies.set(settings.cookie_name_csrf, csrf)
        client.cookies.set(ACTIVE_ORG_COOKIE, str(TEST_ORG_ID))
        client.headers["X-CSRF-Token"] = csrf

    sign_in(login)
    org = await db.get_one(Organization, TEST_ORG_ID)
    company = await db.get_one(Tenant, org.tenant_id)
    for layer in (company, org):
        layer.settings = with_feature(layer.settings, CHAT_PAST_CONVERSATIONS, True)
    model = await db.get_one(Model, configured)
    model.provider = "e2e_scripted"
    model.model_name = "document-artifact-scripted"
    await db.commit()
    monkeypatch.setitem(runner.PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    recent_title = "ordinary recent control"
    recent = await db.get_one(
        Conversation,
        await seed_conversation_with_agent(
            conv_title=recent_title, model_provider="e2e_scripted", model_name="history-fixture"
        ),
    )
    recent.source = "ui"
    db.add(
        ConversationRun(
            user_id=recent.user_id,
            org_id=recent.org_id,
            tenant_id=recent.tenant_id,
            agent_id=recent.agent_id,
            conversation_id=recent.id,
            source="chat",
            status="completed",
            run_source="CHAT",
            input_preview=recent_title,
            started_at=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    await db.commit()
    cid = main_run["conversation_id"]
    rid = UUID(main_run["typed_args"]["instruction_ref"])
    item = (
        await db.scalars(select(ConversationRunInput).where(ConversationRunInput.run_id == rid))
    ).one()
    archive = Archive(cid, rid)
    ordinary = "ordinary-history-control"
    memory = "ordinary-memory-control"
    archive.msgs = [HumanMessage(id=str(item.id), content=ordinary)]
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: archive)
    added = await client.post("/api/memories", json={"scope": "user", "content": memory})
    assert added.status_code == 201
    question = "private-sample-question"
    answer = "private-sample-reply"
    seen = []

    class Reply:
        def model_copy(self, *, update):
            assert update["cache"] is False and update["callbacks"] is None
            return self

        async def ainvoke(self, messages, config):
            assert private_chat_diagnostics() and config["callbacks"] == []
            assert all(value not in str(messages) for value in (memory, ordinary, recent_title))
            seen.append(messages[-1].content)
            return AIMessage(
                content=answer,
                usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )

    monkeypatch.setattr(
        "app.agent_runtime.model_factory.create_chat_model", lambda *args, **kwargs: Reply()
    )

    async def counts():
        return [
            await db.scalar(select(func.count()).select_from(t))
            for t in (
                Conversation,
                ConversationRun,
                ConversationRunInput,
                AgUiCommandReceipt,
                MoldyWork,
                MemoryRecord,
                MemoryProposal,
                MemoryRecallRun,
            )
        ]

    before = await counts()
    root = "/api/moldy/private/sessions"
    opened = await client.post(root, json={"model_id": str(configured)})
    assert opened.status_code == 200
    sid = opened.json()["session_id"]
    url = root + "/" + sid
    headers = {"X-Moldy-Private-Tab": opened.json()["lease"]}
    body = {"request_id": str(uuid4()), "text": question, "revision": 0}
    for _ in range(2):
        response = await client.post(url + "/runs", headers=headers, json=body)
        assert response.status_code == 200
        assert [m["text"] for m in response.json()["messages"]] == [question, answer]
        assert "no-store" in response.headers["cache-control"]
    assert seen == [question]
    snap = await client.get(url + "/snapshot", headers=headers)
    assert question in snap.text and answer in snap.text
    messages = f"/api/conversations/{cid}/messages"

    async def public_views():
        forbidden = (question, answer, sid)
        for path, control in [
            (messages, ordinary),
            (messages + "?view=export", ordinary),
            ("/api/memories", memory),
            ("/api/memories/export?format=markdown", memory),
            ("/api/moldy/home", cid),
            ("/api/moldy/home/starters", None),
            ("/api/moldy/work", None),
            ("/api/conversations/page", recent_title),
            ("/api/conversations/page?q=private-sample", None),
        ]:
            view = await client.get(path)
            assert view.status_code == 200, (path, view.status_code)
            assert not any(s in view.text for s in forbidden)
            if path == "/api/moldy/home/starters":
                assert view.json()["recent"] is False
            if path.endswith("?q=private-sample"):
                assert view.json()["items"] == []
            if control:
                assert control in view.text, path
        main = {"conversation_id": cid, "main": main_run["main"], "kind": "history"}
        for query in (ordinary, "private-sample"):
            hits = await client.post("/api/moldy/history", json={**main, "query": query})
            assert hits.status_code == 200, hits.status_code
            assert not any(s in hits.text for s in forbidden)
            assert bool(hits.json()["items"]) == (query == ordinary)
        for query in ("", "private-sample"):
            result = await client.post(
                "/api/moldy/candidates/search",
                json={
                    "trigger": "+",
                    "query": query,
                    "kinds": ["conversation"],
                    "intent_hint": "view",
                },
            )
            assert result.status_code == 200
            assert not any(s in result.text for s in forbidden)
            if query:
                assert result.json()["items"] == []
            else:
                assert recent_title in result.text and str(recent.id) in result.text
        suggestions = await recent_sessions(
            db, unit_context(TEST_USER_ID), await db.get_one(ConversationRun, rid), []
        )
        assert [row["title"] for row in suggestions["items"]] == [recent_title]
        assert not any(s in str(suggestions) for s in forbidden)
        for suffix in ("", "?view=export"):
            missing = await client.get(f"/api/conversations/{sid}/messages" + suffix)
            assert missing.status_code == 404
            assert question not in missing.text and answer not in missing.text
        assert await counts() == before
        assert question not in caplog.text and answer not in caplog.text

    await public_views()
    assert (await client.delete(url, headers=headers)).status_code == 200
    assert (await client.get(url + "/snapshot", headers=headers)).status_code == 404
    assert not await db.scalar(select(MoldyPrivateSession.id))
    (await db.get_one(LoginSession, login)).revoked_at = datetime.now(UTC)
    fresh = LoginSession(user_id=TEST_USER_ID, expires_at=datetime.now(UTC) + timedelta(days=1))
    db.add(fresh)
    await db.commit()
    assert (await client.get("/api/moldy/home")).status_code == 401
    sign_in(fresh.id)
    assert (await client.get(url + "/snapshot", headers=headers)).status_code == 404
    await public_views()
    assert seen == [question]
