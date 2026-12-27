from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from tests.test_ag_ui_snapshot_history import _checkpoint
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_delegations import followup
from tests.test_returned_turns import TEXT, counts
from tests.test_returned_turns import configured as configured
from tests.test_returned_turns import main_run as main_run
from tests.test_returned_turns import restored as restored


@pytest.mark.parametrize("restored", ["mask"], indirect=True)
@pytest.mark.parametrize(
    ("slot", "example"),
    [(a, b) for a in (1, 2, 3, 4) for b in ("postal", "phone")] + [(2, "named"), (4, "named")],
)
async def test_unknown_id(db, client, restored, monkeypatch, slot, example):
    target, body, q, a = restored
    a.msgs[-1].id = "eddcafed-baab-4bad-abcd-fedcbaabcdea"
    follow = await followup(db, body)
    reply_run = UUID(follow["typed_args"]["instruction_ref"])
    later = await followup(db, follow)
    now = UUID(later["typed_args"]["instruction_ref"])
    derived = "앞서 전달받은 자료의 결론은 " + TEXT
    chain = [
        *a.msgs,
        HumanMessage(
            content="그 결과를 한 줄로 다시 적어줘.", id="eeccaaff-aaba-5abb-abab-fedcbaabcdeb"
        ),
        AIMessage(content=derived, id="fedcbaab-abab-4beb-abab-ffddcceeffaa"),
        HumanMessage(content="새로운 질문", id="bccddeea-cbab-5ceb-8aae-fedcbabcdefc"),
    ]

    from app.services.ag_ui_history_input_ids import is_receipted_input
    from tests.test_conversation_gate_runtime_ids import (
        _DERIVED_PHONE_UUID,
        _PHONE_UUID,
        _POSTAL_UUID,
    )

    ids = {"postal": _POSTAL_UUID, "phone": _PHONE_UUID, "named": _DERIVED_PHONE_UUID}
    chosen = ids[example]
    assert not await is_receipted_input(db, OWNER, UUID(a.cid), UUID(chosen))
    chain[slot].id = chosen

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
    if example != "named":
        assert all(r.status_code == 200 and derived in r.text for r in initial)
        return
    assert all(
        chosen not in r.text and TEXT not in r.text and r.status_code == 422 for r in initial
    )
