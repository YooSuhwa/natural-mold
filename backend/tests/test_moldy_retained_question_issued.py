from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent_runtime.moldy_budget import prepare
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.services import ag_ui_start_input
from app.services.ag_ui_history_input_ids import is_receipted_input
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.agent_runtime.test_moldy_budget import prompt
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_ag_ui_snapshot_history import _checkpoint
from tests.test_conversation_inbox import OWNER
from tests.test_returned_turns import TEXT, config, counts
from tests.test_returned_turns import configured as configured
from tests.test_returned_turns import main_run as main_run
from tests.test_returned_turns import restored as restored

FIRST = "그 결과를 한 줄로 다시 적어줘."
SECOND = "새로운 질문"
ISSUED = {
    "normal": None,
    "legacy-postal": "6fd95fcf-c624-585f-aa52-acef6db709f4",
    "legacy-phone": "deadcafe-abcd-5bad-8fac-a01012345678",
    "protected-postal": "6fd95fcf-c624-585f-aa52-acef6db709f4",
    "protected-phone": "deadcafe-abcd-5bad-8fac-a01012345678",
}


async def recorded_turn(db, client, monkeypatch, body, text, source):
    cid = UUID(body["conversation_id"])
    command = _body(cid)
    command["forwardedProps"] = {"moldy": {"main": body["main"]}}
    command["runId"] = "moldy-" + ("bcdf" if text == FIRST else "cdef") * 8
    command["messages"][0].update(id=command["runId"], content=text)
    candidate = ISSUED[source] if text == FIRST else None
    with monkeypatch.context() as controlled:
        if candidate:
            issue = ag_ui_start_input.uuid5

            def leading(namespace, label):
                if label.startswith("[") and label.endswith("]"):
                    return UUID(candidate)
                return issue(namespace, label)

            controlled.setattr(ag_ui_start_input, "uuid5", leading)
        post = await client.post(_endpoint(cid), json=command)
        assert post.status_code == 200, (post.status_code, post.json()["error"]["code"])
        mid = post.headers["x-moldy-message-id"]
        if candidate:
            assert (mid == candidate) == source.startswith("legacy")
        earlier = await counts(db)
        replay = await client.post(_endpoint(cid), json=command)
        assert replay.status_code == 200 and replay.headers["x-moldy-message-id"] == mid
        assert earlier == await counts(db)
        accepted = await claim_next_input(db, conversation_id=cid, context=OWNER)
        assert accepted and str(accepted.input.id) == mid
        assert accepted.input.input_payload["messages"] == [
            {"id": mid, "content": text, "role": "user"}
        ]
        run = accepted.run
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-g-derived")
        await transition_run(db, run, "completed")
        await db.commit()
    assert await is_receipted_input(db, OWNER, cid, UUID(mid))
    return run.id, mid


@pytest.mark.usefixtures("detached_reader", "concurrent_sqlite_sessions")
@pytest.mark.parametrize(
    ("restored", "source"),
    [("off" if x.startswith("legacy") else "mask", x) for x in ISSUED],
    indirect=["restored"],
)
async def test_issued(db, client, restored, monkeypatch, source):
    target, body, q, a = restored
    a.msgs[-1].id = "eddcafed-baab-4bad-abcd-fedcbaabcdea"
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    reply_run, first = await recorded_turn(db, client, monkeypatch, body, FIRST, source)
    now, last = await recorded_turn(db, client, monkeypatch, body, SECOND, source)
    if source.startswith("legacy"):
        await config(db, "mask")
    derived = "앞서 전달받은 자료의 결론은 " + TEXT
    chain = [
        *a.msgs,
        HumanMessage(content=FIRST, id=first),
        AIMessage(content=derived, id="fedcbaab-abab-4beb-abab-ffddcceeffaa"),
        HumanMessage(content=SECOND, id=last),
    ]

    async def history(config):
        ids = [f"1f1ee397-719c-6f70-8000-0519d9e352e{j}" for j in (1, 2, 3)]
        for n, owner, items in [
            (2, now, chain),
            (1, reply_run, chain[:-1]),
            (0, q.run_id, chain[:2]),
        ]:
            ck = _checkpoint(ids[n], ids[n - 1] if n else None, items, thread=a.cid)
            ck.metadata = {"moldy_run_id": str(owner), "moldy_tenant_id": str(OWNER.tenant_id)}
            ck.pending_writes = []
            yield ck

    monkeypatch.setattr(a, "alist", history)
    base = f"/api/conversations/{a.cid}"

    async def read():
        return [
            await client.get(base + s)
            for s in (
                "/ag-ui/snapshot?display=true",
                "/ag-ui/history-page",
                "/messages",
                "/messages?view=export",
            )
        ] + [
            await client.post(
                "/api/moldy/history",
                json={
                    "conversation_id": a.cid,
                    "main": body["main"],
                    "kind": "history",
                    "query": "열람판",
                },
            )
        ]

    before = await counts(db)
    initial = await read()
    assert before == await counts(db)
    assert all(r.status_code == 200 and derived in r.text for r in initial)
    assert (await client.delete(f"/api/agents/{target}")).status_code == 204
    before = await counts(db)
    after = await read()
    with run_fence_scope(
        RunFence(now, "moldy-eg-g-derived", 1, uuid4(), OWNER, UUID(a.cid), contract_version=1)
    ):
        fitted = await prepare(prompt(chain))
    assert fitted.messages == [chain[-1]]
    assert before == await counts(db)
    assert [r.status_code for r in after] == [200, 200, 200, 404, 200]
    assert all(derived not in r.text and TEXT not in r.text for r in after)
    assert all(FIRST in r.text and SECOND in r.text for r in after[:3])
    if source.startswith("legacy"):
        chain[2].content = "Unverified substitute"
        changed = await read()
        assert [r.status_code for r in changed] == [422, 422, 422, 404, 422]
        assert all(
            derived not in r.text and TEXT not in r.text and "Unverified substitute" not in r.text
            for r in changed
        )
        assert before == await counts(db)
