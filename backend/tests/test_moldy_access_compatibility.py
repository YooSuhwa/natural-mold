from uuid import UUID

import pytest
from pydantic import ValidationError

from app.chat_recovery.receipts import ToolDispatch
from app.schemas.moldy import MainContext, SessionRequest
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start_input import web_request_id

FIRST = {
    "request_id": "00000000-0000-4000-8000-000000000001",
    "mode": "main",
    "intent": "send",
    "expected_generation": 0,
}
CID = "00000000-0000-4000-8000-000000000002"
ADDRESS = {
    "main_conversation_id": CID,
    "main_generation": 0,
    "context_revision": 1,
    "checkpoint_id": None,
}
SELECT = {
    **FIRST,
    "intent": "select_model",
    "model_id": "00000000-0000-4000-8000-000000000004",
    "expected_selection": "d" * 64,
    "previous": {"conversation_id": CID, "main": ADDRESS},
}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (FIRST, "4c6be806891dffd2e3023a209ae528634d6521e1abddbac2de8da8bfb92fc676"),
        (SELECT, "7b4f946206c5a79dc15df5ea60b1b85cd1034d8d2552c256e2ef585e2ee480e5"),
    ],
)
def test_pre_access_session_receipts_keep_their_request_hash(body, expected):
    parsed = SessionRequest.model_validate(body)
    fields = parsed.model_dump(mode="json", exclude={"previous"} if not parsed.previous else set())
    assert ag_ui_request_digest(fields) == expected


def test_addresses_cannot_carry_authority_and_queue_receipts_bind_the_revision():
    with pytest.raises(ValidationError):
        MainContext.model_validate({**ADDRESS, "accessRevision": "f" * 64})
    command = {"threadId": CID, "runId": "first", "forwardedProps": {"moldy": {"main": ADDRESS}}}
    old = ag_ui_request_digest(command)
    variants = {
        ag_ui_request_digest(
            {
                **command,
                "forwardedProps": {"moldy": {"main": ADDRESS, "accessRevision": revision}},
            }
        )
        for revision in ("a" * 64, "b" * 64)
    }
    assert len(variants | {old}) == 3
    assert (
        web_request_id("first")
        == "agui:a7937b64b8caa58f03721bb6bacf5c78cb235febe0e70b1b84cd99541461a08e"
    )


def test_same_tool_call_in_a_child_never_reuses_the_parent_dispatch_slot():
    root = ToolDispatch("turn:1", "moldy_save_private_draft", "a" * 64, False)
    child = ToolDispatch("turn:1", root.tool_name, root.arguments_sha256, False, UUID(CID))
    assert root.storage_id == "turn:1"
    assert child.storage_id.startswith(f"child:{CID}:")
    assert root.effect_kind == child.effect_kind == "external_write"
