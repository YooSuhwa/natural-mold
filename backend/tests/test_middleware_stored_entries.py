"""Stored middleware entries the settings screen cannot show, or that never run.

* The builder and the assistant could add a type the settings catalog hides (the runtime
  installs its own ``summarization``), and the builder stored any name its model wrote.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.middleware_registry import (
    MIDDLEWARE_REGISTRY,
    get_middleware_registry,
    is_offered,
)
from app.schemas.builder import BuilderStatus
from app.services.builder_service import _get_middlewares_catalog, confirm_build, create_session
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_builder_service import _seed_model, _seed_user

# What the runtime installs itself (Deep Agents, or Moldy's own todo/filesystem surface).
RUNTIME_INSTALLED = ("summarization", "filesystem", "subagent", "todo_list")


def test_the_offered_set_is_what_the_settings_picker_shows() -> None:
    # The picker lists /api/middlewares minus superseded and disabled entries.
    picker = {
        entry["type"]
        for entry in get_middleware_registry(exclude_builtin=True)
        if not entry.get("superseded_by") and not entry.get("disabled_reason")
    }
    offered = {key for key in MIDDLEWARE_REGISTRY if is_offered(key)}
    assert offered == picker
    assert {entry["type"] for entry in _get_middlewares_catalog()} == offered
    for hidden in (*RUNTIME_INSTALLED, "anthropic_prompt_caching"):
        assert not is_offered(hidden), hidden
    assert is_offered("human_in_the_loop")  # its stored interrupt_on is read at run time


@pytest.mark.asyncio
async def test_builder_finalization_keeps_only_offered_types(db: AsyncSession) -> None:
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()
    session = await create_session(db, unit_context(TEST_USER_ID), "봇")
    session.status = BuilderStatus.CONFIRMING
    session.draft_config = {
        "name": "Bot",
        "system_prompt": "p",
        "tools": [],
        "middlewares": [
            "tool_retry",
            "summarization",  # the runtime installs its own
            "todo_list",
            "made_up_middleware",  # a name the builder model wrote
            "Tool_Retry",
            "shell_tool",  # disabled
            "pii",  # superseded by guardrails
            "human_in_the_loop",
        ],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session, context=unit_context(TEST_USER_ID))

    assert agent is not None
    assert agent.middleware_configs == [
        {"type": "tool_retry", "params": {}},
        {"type": "human_in_the_loop", "params": {}},
    ]
