"""Only the reviewed resolver can pass the private room execution issuer token."""

import sys
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeAuthz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from tests.rooms.room_execution_fixture import seed_unit_room_execution

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.source_inventory_issuers import (  # noqa: E402
    CLOCK,
    CONTEXT,
    NEWS,
    RESOLVER,
    discover_issuer_sites,
    issuer_sites,
)


def test_production_room_issuer_uses() -> None:
    assert discover_issuer_sites(ROOT / "backend/app") == sorted(
        [
            (CLOCK, "is_room_clock_config", "read clock selection"),
            (CLOCK, "is_room_clock_tool", "read clock tool"),
            (CLOCK, "room_clock_configs", "read clock selection"),
            ("app.agent_runtime.tool_factory", "create_tool_for_runtime", "import clock tool"),
            ("app.agent_runtime.tool_factory", "create_tool_for_runtime", "read clock tool"),
            (NEWS, "RoomNewsTool", "read news selection"),
            (NEWS, "RoomNewsTool.for_connection", "read news selection"),
            (NEWS, "RoomNewsTool.for_connection", "read news tool"),
            (NEWS, "RoomNewsTool.selection", "read news selection"),
            (NEWS, "_news_count", "read news selection"),
            (NEWS, "build_room_news_tool", "read news tool"),
            (NEWS, "configure_room_news", "read news selection"),
            (NEWS, "is_room_news_config", "read news selection"),
            (NEWS, "is_room_news_tool", "read news tool"),
            (NEWS, "room_news_context", "read news tool"),
            (NEWS, "room_news_credential_id", "read news tool"),
            (NEWS, "room_news_tool_id", "read news tool"),
            (CONTEXT, "RoomExecutionContext.__post_init__", "validate"),
            (RESOLVER, "<module>", "import"),
            (RESOLVER, "_resolve", "construct"),
            (RESOLVER, "room_context_for_assignment", "resolve()"),
            (RESOLVER, "room_context_for_input", "resolve()"),
            (RESOLVER, "room_context_for_run", "resolve()"),
            (RESOLVER, "room_context_for_approval", "resolve()"),
            (RESOLVER, "room_context_for_question", "resolve()"),
            (RESOLVER, "recheck_room_execution", "resolve()"),
            (RESOLVER, "recheck_room_execution_locked", "resolve(local_only=True)"),
        ]
    )


async def test_resolved_context_fields_cannot_reissue_authority(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    context = await room_context_for_run(
        db, rows.run.id, actor=rows.actor, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    payload = asdict(context)
    assert "issuer" not in payload
    with pytest.raises(TypeError, match="issuer"):
        RoomExecutionContext(**payload)
    with pytest.raises(ValueError, match="persisted work"):
        RoomExecutionContext(**(payload | {"issuer": object()}))
    with pytest.raises(ValueError, match="issuer"):
        replace(context, run_id=uuid4())


@pytest.mark.parametrize(
    ("imports", "use", "expected"),
    [
        (
            "from app.agent_runtime.room_news_connection import _NewsCapability as selected",
            "selected(context, policy, tool_id, credential_id)",
            ["import news selection", "read news selection"],
        ),
        (
            "from app.agent_runtime import room_news_connection as news",
            "news.RoomNewsTool.from_function(handler)",
            ["read news tool"],
        ),
        (
            "from app.agent_runtime.room_clock_approval import _SELECTION as selected",
            "selected",
            ["import clock selection", "read clock selection"],
        ),
        (
            "from app.agent_runtime import room_clock_approval as clock",
            "clock.RoomClockTool.from_function(handler)",
            ["read clock tool"],
        ),
        (
            "from .room_execution_context import RoomExecutionContext as Context, _ISSUER as key",
            "Context(issuer=key)",
            ["import", "construct"],
        ),
        (
            "from app.authz import room_execution_context as ctx",
            "ctx.RoomExecutionContext(issuer=ctx._ISSUER)",
            ["construct"],
        ),
        (
            "import app.authz.room_execution_context as ctx\n"
            "from dataclasses import replace as new",
            "new(context, issuer=ctx._ISSUER)",
            ["read"],
        ),
        (
            "from app.authz import room_execution_scope as scope",
            "scope._ISSUER",
            ["read"],
        ),
        (
            "from .room_execution_scope import _resolve as restore",
            "restore(context, local_only=True)",
            ["import resolver", "resolve(local_only=True)"],
        ),
        (
            "from app.authz import room_execution_scope as scope",
            "scope._resolve(context, **options)",
            ["resolve(**options)"],
        ),
        (
            "import unrelated as ctx",
            "ctx._ISSUER",
            [],
        ),
    ],
)
def test_new_issuer_consumer_is_identified_by_module_and_owner(
    imports: str, use: str, expected: list[str]
) -> None:
    module = "app.authz.future"
    source = f"{imports}\ndef additional_reader(context):\n    return {use}\n"
    assert issuer_sites(module, source) == [
        (module, "<module>" if action.startswith("import") else "additional_reader", action)
        for action in expected
    ]
