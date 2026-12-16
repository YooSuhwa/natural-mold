"""P4 (1-6): a per-user binding error found after the call names the called resource.

Plan 1-6/1-A11: the in-run card points at the one resource whose binding is missing,
so the item carries the configured tool's ``(type, id)`` — not a generic ``tool``.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool, StructuredTool

from app.agent_runtime.runtime.connection_guard_items import BINDING_REQUIRED
from app.config import settings
from tests.authz.f07_support import Ledger, calls, guard, interrupts, run_graph

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
SERVER = "5d7c9a55-6a2e-4c43-9c0c-1f3f3f7f2a10"


def _unbound_tool(ledger: Ledger, name: str) -> BaseTool:
    async def run(q: str) -> str:
        ledger.ran.append(name)
        return f"{BINDING_REQUIRED}: connect your account first"

    return StructuredTool.from_function(coroutine=run, name=name, description=name)


@pytest.mark.asyncio
async def test_binding_error_after_the_call_carries_the_configured_resource() -> None:
    ledger = Ledger()
    middleware = guard(ledger, resources={"slack_post": ("mcp_server", SERVER)})
    run = run_graph(
        [calls("slack_post"), AIMessage(content="done")],
        [_unbound_tool(ledger, "slack_post")],
        [middleware],
    )

    (payload,) = interrupts(await run.start())

    (item,) = payload["items"]
    assert (item["resource_type"], item["resource_id"]) == ("mcp_server", SERVER)
    assert item["tool_names"] == ["slack_post"]
    assert item["connect"] == {"kind": "binding"} and item["credential_id"] is None


@pytest.mark.asyncio
async def test_binding_error_on_an_unconfigured_tool_keeps_the_generic_item() -> None:
    ledger = Ledger()
    run = run_graph(
        [calls("loose"), AIMessage(content="done")],
        [_unbound_tool(ledger, "loose")],
        [guard(ledger)],
    )

    (payload,) = interrupts(await run.start())

    (item,) = payload["items"]
    assert (item["resource_type"], item["resource_id"]) == ("tool", None)


@pytest.fixture
def card_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The in-run card carries the requirement with the card flag on (rollout: 카드(1-6))."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


def _card(payload: dict[str, Any]) -> list[dict[str, Any]]:
    from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields

    return interrupt_fields(payload)["metadata"]["moldy"]["items"]


def _item(server: str, kind: str, **extra: object) -> dict[str, Any]:
    return {
        "resource_type": "mcp_server",
        "resource_id": server,
        "resource_name": "Slack",
        "tool_names": [f"tool_{server[:4]}"],
        "credential_id": "cred-1",
        "fixable_by": "me",
        "connect": {"kind": kind, **extra},
    }


@pytest.mark.usefixtures("card_flag")
def test_a_scope_upgrade_bundled_with_an_expiry_keeps_its_widened_scope() -> None:
    """1-A12: one step hits a 401 on one server and ``insufficient_scope`` on another; the
    bundle's reason collapses, the scope upgrade still asks for the widened scope."""
    from app.agent_runtime.runtime.connection_guard_items import bundle

    expired = _item("aaaa-1", "oauth")
    upgrade = _item("bbbb-2", "oauth", scope="read write")
    payload = bundle([("expired", expired), ("scope_upgrade", upgrade)])
    assert payload is not None and payload["reason"] == "auth_needed"

    by_id = {i["connection"]["resource"]["id"]: i["connection"] for i in _card(payload)}

    assert by_id["bbbb-2"]["reason"] == "scope_upgrade"
    assert by_id["bbbb-2"]["connect"]["scope"] == "read write"
    assert by_id["aaaa-1"]["reason"] == "expired"


def test_one_reason_bundles_keep_their_items_as_they_were() -> None:
    from app.agent_runtime.runtime.connection_guard_items import bundle

    payload = bundle([("expired", _item("aaaa-1", "oauth"))])
    assert payload is not None
    assert "reason" not in payload["items"][0]


@pytest.mark.usefixtures("card_flag")
def test_an_unbound_server_with_the_users_credential_is_missing_not_expired() -> None:
    """1-A11: the guard's binding item names the user's per-user credential, but the server
    was never connected: the card says to connect it, as the start-stage card does."""
    from app.agent_runtime.runtime.connection_guard_items import bundle

    payload = bundle([("auth_needed", _item("bbbb-2", "binding"))])
    assert payload is not None

    (shown,) = _card(payload)

    assert shown["connection"]["reason"] == "missing"
    assert shown["connection"]["connect"]["kind"] == "binding"
