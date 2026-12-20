"""Reject competing document selections before the main conversation can accept a run."""

from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.conversation_gate import ConversationGateConfig
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import context_command, seed_context_attachment
from tests.test_conversation_gate_web_input_shapes import _endpoint, _publish_policy
from tests.test_conversation_gate_web_input_shapes import draft as draft


@pytest.mark.usefixtures("detached_reader")
@pytest.mark.parametrize("kind", ["file", "artifact"])
@pytest.mark.parametrize("split", [True, False])
async def test_same_version_two_blocks_never_write_an_input(
    client: AsyncClient,
    db: AsyncSession,
    draft: Conversation,
    tmp_path: Path,
    kind: str,
    split: bool,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    uploaded = await seed_context_attachment(db, draft.id, tmp_path)
    await db.commit()
    command = context_command(draft.id, uploaded.id, "two-selections")
    resources = command["forwardedProps"]["moldy"]["resourceContext"]["resources"]
    ref = resources[0]
    if kind == "artifact":
        ref.update(kind="artifact", version_id=str(uuid4()))
    selection = {
        "run_id": str(uuid4()),
        "job_id": str(uuid4()),
        "revision": 1,
        "blocks": ["d" * 64],
    }
    ref["document_selection"] = selection
    if split:
        resources.append({**ref, "document_selection": {**selection, "blocks": ["e" * 64]}})
    else:
        selection["blocks"] = ["d" * 64, "e" * 64]
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 422
    for cls in (ConversationRun, ConversationRunInput):
        assert not await db.scalar(select(cls.id).where(cls.conversation_id == draft.id))
