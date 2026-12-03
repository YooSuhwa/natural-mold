"""A multi-model room run cannot stamp the root model's tariff on its other calls."""

from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.room_execution_scope import room_context_for_run
from app.services.prepared_run_adapter import _execution_metadata  # noqa: PLC2701
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def test_graph_routes_determine_whether_stream_has_one_catalog_tariff(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    scope = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    root = AgentConfig(
        org_context=scope,
        provider="openai",
        model_name="root",
        base_url=None,
        api_key=None,
        system_prompt="",
        tools_config=[],
        thread_id=str(scope.conversation_id),
        cost_per_input_token=0.01,
        cost_per_output_token=0.02,
    )
    fallback = replace(root, model_fallback_chain=[{"model_name": "alternate"}])
    selector = replace(
        root,
        middleware_configs=[{"type": "llm_tool_selector", "params": {"model": "openai:selector"}}],
    )
    assert root.stream_token_rates == (0.01, 0.02)
    assert fallback.stream_token_rates == selector.stream_token_rates == (None, None)
    # A prepared lease delivers a graph with the same fallback, using a stripped execution config.
    prepared = _execution_metadata(fallback, {})
    assert not prepared.model_fallback_chain and prepared.stream_token_rates == (None, None)
    assert _execution_metadata(root, {"worker": "Worker"}).stream_token_rates == (None, None)
    assert replace(fallback, org_context=rows.actor).stream_token_rates == (0.01, 0.02)
