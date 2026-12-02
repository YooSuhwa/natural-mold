"""Model tools cannot turn a personal chat capability into authority over a room."""

from __future__ import annotations

import sys
from pathlib import Path
from textwrap import dedent

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_reference import queries
from app.conversation_reference.queries import ReferenceScope, ReferenceUnavailable
from tests.test_chat_resource_context_support import seed_resource_context
from tests.test_conversation_reference import OWNER, _allow, _artifact, _conversation

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from rooms_contract.entry_tools import (  # noqa: E402
    REFERENCE,
    Entry,
    check,
    discover,
    scan_module,
)


def test_registered_tool_entries_have_reviewed_room_contracts() -> None:
    assert check(discover()) == []


@pytest.mark.parametrize(
    ("source", "tool", "selector"),
    [
        (
            """
            async def copy(target_conversation_id): ...
            exported = StructuredTool.from_function(coroutine=copy, name="export")
            """,
            "export",
            "target_conversation_id",
        ),
        (
            """
            class Payload(BaseModel):
                target: str = Field(alias="threadId")
            @tool("copy", args_schema=Payload)
            def callback(target): ...
            """,
            "copy",
            "threadId",
        ),
        (
            """
            def read(artifact_id): ...
            def build(): return tool("read", read, Payload, "Read one file")
            """,
            "read",
            "artifact_id",
        ),
        (
            """
            from langchain_core.tools import tool as register
            class Ref(BaseModel):
                conversation_id: str
            class Request(BaseModel):
                refs: list[Ref]
            class Extended(Request): ...
            @register(args_schema=Extended)
            def nested(refs): ...
            """,
            "nested",
            "refs.conversation_id",
        ),
    ],
)
def test_new_id_receiving_tool_needs_a_review(source: str, tool: str, selector: str) -> None:
    entry = Entry("new/tool.py", tool, (selector,))
    actual = scan_module(entry.module, dedent(source))
    assert actual == {entry}
    assert f"unreviewed: {entry}" in check(actual)


def test_implicit_tool_and_changed_selector_fail_the_review() -> None:
    original = Entry(REFERENCE, "read_conversation", ("conversation_id",))
    changed = Entry(REFERENCE, "read_conversation", ("thread_id",))
    extra = Entry(REFERENCE, "all_files")
    source = """
        @tool
        async def all_files(): ...
        @tool
        async def read_conversation(thread_id): ...
    """
    actual = scan_module(REFERENCE, dedent(source))
    assert actual == {changed, extra}
    issues = check(actual)
    assert f"missing or changed: {original}" in issues
    assert f"unreviewed: {extra}" in issues
    assert f"unreviewed: {changed}" in issues
    assert scan_module("ordinary.py", "@tool\ndef untouched(query: str): ...") == set()
    assert scan_module("new/tools.py", "@tool\ndef recall(): return state.get('thread_id')") == {
        Entry("new/tools.py", "recall")
    }


async def test_room_source_cannot_be_a_personal_history_origin_or_target(
    db: AsyncSession, tmp_path: Path
) -> None:
    seeded = await seed_resource_context(db)
    await _allow(db)
    agent = seeded.agent
    earlier = await _conversation(db, agent, "private text")
    room = await _conversation(db, agent, "room text")
    await db.commit()
    private_file = await _artifact(earlier.id, agent.id, tmp_path, "private.txt")
    room_file = await _artifact(room.id, agent.id, tmp_path, "room.txt")
    # Set the synthetic source only after creating its existing file. The private
    # artifact writer itself closes once the conversation acquires the room source.
    room.source = "room"
    await db.commit()

    private = ReferenceScope(OWNER, agent.id, seeded.conversation.id)
    assert [hit.id for hit in await queries.search_conversations(db, private, "")] == [earlier.id]
    assert [hit.id for hit in await queries.list_artifacts(db, private)] == [private_file]
    assert await queries.list_artifacts(db, private, conversation_id=room.id) == []
    with pytest.raises(ReferenceUnavailable):
        await queries.read_conversation(db, private, room.id)
    with pytest.raises(ReferenceUnavailable):
        await queries.read_artifact(db, private, room_file)
    # C3 resolves its destination through this same-owner query before posting any message.
    assert await queries.message_target(db, private, earlier.id) == earlier.title
    assert await queries.message_target(db, private, room.id) is None

    bound = ReferenceScope(OWNER, agent.id, room.id)
    with pytest.raises(ReferenceUnavailable):
        await queries.search_conversations(db, bound, "")
    with pytest.raises(ReferenceUnavailable):
        await queries.read_artifact(db, bound, private_file)
