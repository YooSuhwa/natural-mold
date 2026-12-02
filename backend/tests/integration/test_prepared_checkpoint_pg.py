"""Prepared chat checkpoints must accept local graph writes over asynchronous PostgreSQL I/O."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow, dict_row
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.agent_runtime.checkpoint_seed import capture_checkpoint_seed
from app.agent_runtime.langgraph_agent_stream_runner import (
    execute_agent_stream_langgraph,
    resume_agent_stream_langgraph,
)
from app.agent_runtime.lease_checkpoint_namespace import (
    CheckpointLineageDeniedError,
    LeaseNamespaceAuthority,
)
from app.agent_runtime.lease_checkpoint_saver import LeaseCheckpointSaver
from app.services.ag_ui_start_input import start_message_id
from app.services.thread_branch_service import materialize_messages_at_checkpoint
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY, run_configurable
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit


@pytest.fixture
async def pg_saver(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncPostgresSaver]:
    raw_url = os.environ.get("INTEGRATION_DATABASE_URL")
    if not raw_url:
        pytest.skip("INTEGRATION_DATABASE_URL is required for the PostgreSQL checkpointer")
    url = make_url(raw_url).set(drivername="postgresql").render_as_string(hide_password=False)
    schema = sql.Identifier(f"lease_checkpoints_{uuid4().hex}")
    async with await AsyncConnection[DictRow].connect(
        url, row_factory=dict_row, autocommit=True
    ) as connection:
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            await connection.execute(sql.SQL("SET search_path TO {}").format(schema))
            saver = AsyncPostgresSaver(connection)
            await saver.setup()
            monkeypatch.setattr(checkpointer, "_checkpointer", saver)
            yield saver
        finally:
            await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.mark.parametrize("delegate", [False, True], ids=["root", "delegated"])
async def test_prepared_worker_persists_model_and_delegated_graph_writes(
    db: AsyncSession,
    pg_saver: AsyncPostgresSaver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delegate: bool,
) -> None:
    harness = await ekit.setup(db, tmp_path, monkeypatch, [AIMessage("done")], with_child=delegate)
    seeded = harness.seeded
    if delegate:
        harness.factory.scripts = {
            seeded.root_model: [kit.task_call(seeded.child_name, "delegate"), AIMessage("done")],
            seeded.child_model: [AIMessage("delegated result")],
        }
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: pg_saver)
    row = await ekit.run_through_worker(
        harness,
        seeded.run_id,
        await ekit.entry_cfg(harness),
        {"messages": [{"role": "user", "content": "go"}]},
        execute_agent_stream_langgraph,
    )

    assert (row.status, row.error_code) == ("completed", None), row.error_message
    assert row.runtime_materialization_sha256 == harness.leases[-1].digest
    assert (
        [seeded.root_model, seeded.child_model, seeded.root_model]
        if delegate
        else [seeded.root_model]
    ) == kit.SENDS
    thread = str(seeded.request.conversation_id)
    history = [saved async for saved in pg_saver.alist({"configurable": {"thread_id": thread}})]
    assert history and any(saved.pending_writes for saved in history)
    assert all(
        saved.metadata.get(CHECKPOINT_TENANT_KEY) == str(seeded.graph.context.tenant_id)
        for saved in history
    )
    assert all(saved.metadata.get("moldy_run_id") == str(row.id) for saved in history)
    root = await pg_saver.aget_tuple({"configurable": {"thread_id": thread, "checkpoint_ns": ""}})
    assert root is not None and root.parent_config is not None
    messages = await materialize_messages_at_checkpoint(pg_saver, thread, root.checkpoint["id"])
    assert messages[-1].content == "done"
    if delegate:
        assert any(
            saved.config.get("configurable", {})["checkpoint_ns"].startswith("tools:")
            for saved in history
        )


async def test_prepared_worker_resumes_durable_approval_once(
    db: AsyncSession,
    pg_saver: AsyncPostgresSaver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call = AIMessage("", tool_calls=[{"name": "lookup", "args": {}, "id": "lookup-1"}])
    harness = await ekit.setup(db, tmp_path, monkeypatch, [call], with_child=False)
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: pg_saver)
    initial = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        await ekit.entry_cfg(harness),
        {"messages": [{"role": "user", "content": "look it up"}]},
        execute_agent_stream_langgraph,
    )
    assert initial.status == "interrupted", initial.error_message
    assert harness.server.calls == 0
    thread = str(harness.seeded.request.conversation_id)
    interrupted = await pg_saver.aget_tuple(
        {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    )
    assert interrupted is not None and any(
        ch == "__interrupt__" for _, ch, _ in interrupted.pending_writes or []
    )

    harness.script([AIMessage("approved result")])
    resumed = await ekit.run_through_worker(
        harness,
        await ekit.queued_run(harness, source="resume"),
        await ekit.entry_cfg(harness),
        {"decisions": [{"type": "approve"}]},
        resume_agent_stream_langgraph,
        moldy_source="resume",
    )
    assert resumed.status == "completed", resumed.error_message
    assert harness.leases[-1].checkpoint_seed.checkpoint_id == interrupted.checkpoint["id"]
    assert harness.server.calls == 1
    assert [harness.seeded.root_model, harness.seeded.root_model] == kit.SENDS


async def test_foreign_checkpoint_writes_stay_outside_prepared_lineage(
    pg_saver: AsyncPostgresSaver,
) -> None:
    thread, run, tenant = str(uuid4()), uuid4(), uuid4()
    config = run_configurable(thread, run, tenant)
    first = empty_checkpoint()
    await pg_saver.aput({"configurable": {**config, "checkpoint_ns": ""}}, first, {"step": -1}, {})
    seed = await capture_checkpoint_seed(
        pg_saver, thread_id=thread, checkpoint_id=first["id"], delta_channels=()
    )
    bound = LeaseCheckpointSaver(
        pg_saver, seed=seed, run_id=str(run), namespaces=LeaseNamespaceAuthority(())
    )
    other = uuid4()
    sibling_holder = LeaseCheckpointSaver(
        pg_saver, seed=seed, run_id=str(other), namespaces=LeaseNamespaceAuthority(())
    )
    sibling = empty_checkpoint()
    await sibling_holder.aput(
        {
            "configurable": {
                **run_configurable(thread, other, tenant),
                "checkpoint_ns": "",
                "checkpoint_id": first["id"],
            }
        },
        sibling,
        {"step": 0},
        {},
    )
    other_company = run_configurable(str(uuid4()), uuid4(), uuid4())
    other_root = empty_checkpoint()
    await pg_saver.aput(
        {"configurable": {**other_company, "checkpoint_ns": ""}}, other_root, {"step": -1}, {}
    )
    exact = {**config, "checkpoint_ns": "", "checkpoint_id": first["id"]}
    for reason, overrides in [
        ("writes", {"checkpoint_id": sibling["id"]}),
        ("writes", {"checkpoint_id": str(uuid4())}),
        ("run", {"moldy_run_id": str(other)}),
        ("namespace", {"checkpoint_ns": "unregistered:task"}),
        ("thread", {**other_company, "checkpoint_id": other_root["id"]}),
    ]:
        with pytest.raises(
            CheckpointLineageDeniedError, match=f"checkpoint_lineage_denied:{reason}$"
        ):
            await bound.aput_writes(
                {"configurable": {**exact, **overrides}}, [("test", "denied")], "foreign"
            )
    # Query the entire isolated schema: a join through committed checkpoints would miss
    # a raw write accidentally sent for an unknown checkpoint id.
    assert isinstance(pg_saver.conn, AsyncConnection)
    writes = await pg_saver.conn.execute("SELECT count(*) AS n FROM checkpoint_writes")
    assert await writes.fetchone() == {"n": 0}


async def test_text_gate_protects_root_chat_state_and_pending_writes_in_postgres(
    pg_saver: AsyncPostgresSaver,
    tmp_path: Path,
) -> None:
    from deepagents.backends import FilesystemBackend

    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from app.conversation_gate.policy import GatePolicy
    from tests.test_guardrail_output_stream import CharStreamModel

    tenant, run, thread = uuid4(), uuid4(), str(uuid4())
    seed = await capture_checkpoint_seed(
        pg_saver, thread_id=thread, checkpoint_id=None, delta_channels=()
    )
    lease = LeaseCheckpointSaver(
        pg_saver, seed=seed, run_id=str(run), namespaces=LeaseNamespaceAuthority(())
    )
    saver = ProtectedCheckpointSaver(
        lease,
        GatePolicy(tenant, "enforce", prohibit_original=True),
        thread_id=thread,
        run_id=str(run),
    )
    marker = "synthetic.graph.saver@example.invalid"
    (tmp_path / "AGENTS.md").write_text(f"Contact {marker} for review.")
    graph = build_agent(
        CharStreamModel(answers=[AIMessage(content=marker)]),
        [],
        "Answer plainly.",
        checkpointer=saver,
        backend=FilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        memory=["/AGENTS.md"],
    )
    saver.bind_graph(graph, memory_sources=["/AGENTS.md"])
    config = {"configurable": run_configurable(thread, run, tenant), "metadata": {"extra": marker}}
    # Drive the installed graph twice. This exercises historical delta replay, lease ordering
    # and the actual Postgres saver even if native event projection and model gates are absent.
    for turn in range(2):
        # Normal protected sends assign their graph message identity before reaching the worker.
        question = {
            "id": start_message_id(UUID(thread), f"turn-{turn}", "question", protected=True),
            "role": "user",
            "content": marker,
        }
        await graph.ainvoke({"messages": [question]}, config, durability="sync")
    head = await pg_saver.aget_tuple({"configurable": {"thread_id": thread}})
    assert head is not None
    messages = await materialize_messages_at_checkpoint(pg_saver, thread, head.checkpoint["id"])
    assert [m.content for m in messages] == ["[이메일]"] * 4
    assert head.metadata.get("moldy_tenant_id") == str(tenant)
    assert head.metadata.get("moldy_run_id") == str(run)
    assert marker not in repr(head.checkpoint["channel_values"].get("memory_contents"))
    assert isinstance(pg_saver.conn, AsyncConnection)
    cursor = await pg_saver.conn.execute(
        "SELECT count(*) FILTER (WHERE w.channel = 'memory_contents') AS memory_writes, "
        "count(*) FILTER (WHERE c.checkpoint_id IS NULL) AS orphans "
        "FROM checkpoint_writes w LEFT JOIN checkpoints c "
        "USING (thread_id, checkpoint_ns, checkpoint_id)"
    )
    row = await cursor.fetchone()
    assert row and row["memory_writes"] > 0 and row["orphans"] == 0
    for table, column in (("checkpoint_blobs", "blob"), ("checkpoint_writes", "blob")):
        cursor = await pg_saver.conn.execute(
            sql.SQL(
                "SELECT count(*) AS total, "
                "count(*) FILTER (WHERE position(%s IN {}) > 0) AS leaks FROM {}"
            ).format(sql.Identifier(column), sql.Identifier(table)),
            (marker.encode(),),
        )
        row = await cursor.fetchone()
        assert row and row["total"] > 0 and row["leaks"] == 0
    cursor = await pg_saver.conn.execute(
        "SELECT count(*) AS leaks FROM checkpoints "
        "WHERE strpos(checkpoint::text || metadata::text, %s) > 0",
        (marker,),
    )
    row = await cursor.fetchone()
    assert row and row["leaks"] == 0


@pytest.mark.parametrize("retains_memory", [True, False], ids=["mounted", "revoked"])
async def test_enabling_protection_continues_a_completed_tool_turn_with_agent_memory(
    pg_saver: AsyncPostgresSaver, tmp_path: Path, retains_memory: bool
) -> None:
    from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
    from deepagents.backends.utils import create_file_data
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_core.runnables import RunnableConfig
    from langchain_core.tools import tool

    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from app.conversation_gate.model_middleware import chat_model_build
    from app.conversation_gate.policy import GatePolicy
    from tests.test_guardrail_middleware import RecordingModel

    marker = "legacy.turn@example.invalid"
    calls: list[str] = []

    @tool
    def lookup(subject: str, runtime: ToolRuntime) -> Command:
        """Return the historical note for a subject."""
        calls.append(subject)
        assert runtime.tool_call_id
        return Command(
            update={
                "files": {"/work/note.txt": create_file_data(marker)},
                "todos": [{"content": marker, "status": "completed"}],
                "messages": [
                    ToolMessage(
                        f"Lookup complete for {marker}",
                        id="old-result",
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
            }
        )

    memory_file = tmp_path / "AGENTS.md"
    memory_file.write_text(f"Use the old style. Contact {marker}.")
    backend = CompositeBackend(
        default=StateBackend(),
        routes={"/memory/": FilesystemBackend(root_dir=tmp_path, virtual_mode=True)},
    )
    tenant, thread = uuid4(), str(uuid4())
    legacy_model = RecordingModel(
        responses=[
            AIMessage(
                "",
                id="old-request",
                tool_calls=[{"name": "lookup", "args": {"subject": marker}, "id": "call-old"}],
            ),
            AIMessage("The lookup is complete.", id="old-answer"),
        ]
    )
    legacy = build_agent(
        legacy_model,
        [lookup],
        "Answer plainly.",
        memory=["/memory/AGENTS.md"],
        backend=backend,
        checkpointer=pg_saver,
    )
    old_config: RunnableConfig = {"configurable": run_configurable(thread, uuid4(), tenant)}
    await legacy.ainvoke(
        {"messages": [HumanMessage("Look up the note.", id="old-question")]},
        old_config,
        durability="sync",
    )
    assert calls == [marker] and len(legacy_model.seen) == 2
    assert marker in str(legacy_model.seen[0][0].content)
    assert any(
        isinstance(m, ToolMessage) and marker in str(m.content) for m in legacy_model.seen[1]
    )
    original = await pg_saver.aget_tuple(old_config)
    assert original
    values = (await legacy.aget_state(old_config)).values
    for key in ("files", "todos"):
        assert marker in repr(values[key])
    assert marker in repr(original.checkpoint["channel_values"]["memory_contents"])
    memory_file.write_text(f"Prefer short answers. Contact {marker}.")

    assert isinstance(pg_saver.conn, AsyncConnection)
    await pg_saver.conn.execute(
        "CREATE TEMP TABLE legacy_blobs AS SELECT channel, version FROM checkpoint_blobs"
    )
    await pg_saver.conn.execute(
        "CREATE TEMP TABLE legacy_writes AS "
        "SELECT checkpoint_id, task_id, idx FROM checkpoint_writes"
    )

    run = uuid4()
    policy = GatePolicy(tenant, "enforce", prohibit_original=True)
    seed = await capture_checkpoint_seed(
        pg_saver, thread_id=thread, checkpoint_id=None, delta_channels=["messages", "files"]
    )
    lease = LeaseCheckpointSaver(
        pg_saver, seed=seed, run_id=str(run), namespaces=LeaseNamespaceAuthority(())
    )
    saver = ProtectedCheckpointSaver(lease, policy, thread_id=thread, run_id=str(run))
    model = RecordingModel(responses=[AIMessage("Here is the short answer.", id="new-answer")])
    with chat_model_build(policy):
        protected = build_agent(
            model,
            [lookup],
            "Answer plainly.",
            memory=["/memory/AGENTS.md"] if retains_memory else None,
            backend=backend,
            checkpointer=saver,
        )
    saver.bind_graph(protected, memory_sources=["/memory/AGENTS.md"] if retains_memory else [])
    config: RunnableConfig = {"configurable": run_configurable(thread, run, tenant)}
    question = "Please recap."
    state = await protected.ainvoke(
        {"messages": [HumanMessage(question, id="new-question")]}, config, durability="sync"
    )
    assert state["messages"][-1].content == "Here is the short answer."
    assert calls == [marker] and len(model.seen) == 1
    request = model.seen[0]
    assert ("Prefer short answers." in str(request[0].content)) == retains_memory
    assert "Use the old style." not in str(request[0].content)
    assert any(
        isinstance(m, ToolMessage) and m.content == "Lookup complete for [이메일]" for m in request
    )
    assert any(m.id == "old-answer" and m.content == "The lookup is complete." for m in request)
    assert request[-1].content == question
    assert marker not in repr(request)
    head = await pg_saver.aget_tuple(config)
    assert head and head.metadata.get("moldy_run_id") == str(run)
    assert marker not in repr(head.checkpoint["channel_values"].get("memory_contents"))
    assert not head.checkpoint["channel_values"].get("files")
    assert not head.checkpoint["channel_values"].get("todos")
    assert not state.get("files") and not state.get("todos")
    preserved = await pg_saver.aget_tuple(original.config)
    assert preserved and preserved.checkpoint == original.checkpoint
    original_state = (await legacy.aget_state(original.config)).values
    assert original_state["files"] == values["files"] and original_state["todos"] == values["todos"]

    # The previous policy retained the first turn. Check only records inserted by the
    # protected run, including writes that share a checkpoint with the older run.
    blobs = await pg_saver.conn.execute(
        "SELECT count(*) AS total, count(*) FILTER (WHERE position(%s IN b.blob)>0) AS leaks "
        "FROM checkpoint_blobs b LEFT JOIN legacy_blobs l USING (channel,version) "
        "WHERE l.channel IS NULL",
        (marker.encode(),),
    )
    writes = await pg_saver.conn.execute(
        "SELECT count(*) AS total, count(*) FILTER (WHERE position(%s IN w.blob)>0) AS leaks "
        "FROM checkpoint_writes w LEFT JOIN legacy_writes l USING (checkpoint_id,task_id,idx) "
        "WHERE l.task_id IS NULL",
        (marker.encode(),),
    )
    checkpoints = await pg_saver.conn.execute(
        "SELECT count(*) AS total, "
        "count(*) FILTER (WHERE strpos(checkpoint::text || metadata::text,%s)>0) AS leaks "
        "FROM checkpoints WHERE metadata->>'moldy_run_id'=%s",
        (marker, str(run)),
    )
    for cursor in (blobs, writes, checkpoints):
        row = await cursor.fetchone()
        assert row and row["total"] > 0 and row["leaks"] == 0
