"""Tool connection card, P5: in-run requirements name the credential definition to connect.

The card opens the binding and key dialogs filtered by ``connect.definition_key``
(requirement format). The MCP 401 item and the scope step-up item fill it from the
server's configured definition, which ``mcp_auth_fields`` carries in the tool config. A
``fixable_by=owner`` item shown to a viewer who cannot see the agent's settings never
carries it (``to_public``).
"""

from __future__ import annotations

import types
from collections.abc import Mapping
from typing import Any

import pytest

from app.agent_runtime import mcp_auth_context
from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.agent_runtime.mcp_auth_context import (
    McpAuthContext,
    auth_error_result,
    mcp_auth_fields,
)
from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.credentials.mcp_oauth_step_up import ScopeChallenge
from tests.authz.f12_mock_mcp import mcp_config

ACTOR = "66666666-6666-6666-6666-666666666666"
SERVER = "11111111-1111-1111-1111-111111111111"
DEFINITION = "mcp_oauth2"


@pytest.fixture(autouse=True)
def _fresh_budgets() -> None:
    mcp_auth_context._BUDGETS.clear()


def _connection(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The public requirement of the payload's only item, as the AG-UI wire carries it."""

    (item,) = interrupt_fields(dict(payload))["metadata"]["moldy"]["items"]
    return item["connection"]


# --- MCP tool config ---------------------------------------------------------------------


def test_mcp_auth_fields_carry_the_servers_configured_definition() -> None:
    per_user = types.SimpleNamespace(
        name="Slack",
        user_id=ACTOR,
        credential_mode="per_user",
        credential_definition_key=DEFINITION,
    )
    shared = types.SimpleNamespace(
        name="Slack",
        user_id=ACTOR,
        credential_mode="shared",
        credential_definition_key=None,
        credential=types.SimpleNamespace(definition_key="http_bearer"),
    )

    assert mcp_auth_fields(per_user, None, ACTOR)["credential_definition_key"] == DEFINITION
    # A shared server without its own definition: its loaded credential's, like readiness.
    assert mcp_auth_fields(shared, None, ACTOR)["credential_definition_key"] == "http_bearer"


# --- MCP 401 and scope step-up -------------------------------------------------------------


def _context(fixable_by: str) -> McpAuthContext:
    context = McpAuthContext.from_config(
        mcp_config(credential_definition_key=DEFINITION, credential_fixable_by=fixable_by)
    )
    assert context is not None
    return context


async def _mcp_payload(error: McpAuthError, fixable_by: str) -> dict[str, Any]:
    _, artifact = await auth_error_result(error, _context(fixable_by), "post_message")
    interrupt = artifact[mcp_auth_context.ARTIFACT_KEY]["interrupt"]
    assert interrupt is not None
    return interrupt


# ``invalid_request`` keeps the 401 path from writing the credential row.
UNAUTHORIZED = McpAuthError("auth_required", 401, error_code="invalid_request")
SCOPE = McpAuthError(
    "insufficient_scope", 403, challenge=ScopeChallenge(scope="write", resource_metadata=None)
)


@pytest.mark.asyncio
async def test_mcp_401_me_item_carries_the_servers_definition() -> None:
    connection = _connection(await _mcp_payload(UNAUTHORIZED, "me"))

    assert connection["fixable_by"] == "me"
    assert connection["resource"]["id"] == SERVER
    assert connection["connect"]["definition_key"] == DEFINITION


@pytest.mark.asyncio
async def test_mcp_401_owner_item_hides_the_definition() -> None:
    connection = _connection(await _mcp_payload(UNAUTHORIZED, "owner"))

    assert connection["reason"] == "owner_repair"
    assert "definition_key" not in connection["connect"]


@pytest.mark.asyncio
async def test_scope_step_up_me_item_carries_the_servers_definition() -> None:
    connection = _connection(await _mcp_payload(SCOPE, "me"))

    assert connection["reason"] == "scope_upgrade"
    assert connection["connect"]["scope"] == "read write"
    assert connection["connect"]["definition_key"] == DEFINITION


@pytest.mark.asyncio
async def test_scope_step_up_owner_item_hides_the_definition() -> None:
    connection = _connection(await _mcp_payload(SCOPE, "owner"))

    assert connection["reason"] == "owner_repair"
    assert "definition_key" not in connection["connect"]


# --- Connection guard pre-call items -----------------------------------------------------


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
async def test_guard_pre_call_me_item_carries_the_credentials_definition() -> None:
    from app.agent_runtime.runtime.connection_guard_policy import CredentialState
    from tests.authz.f07_support import (
        ME,
        Ledger,
        calls,
        guard,
        guarded,
        interrupts,
        plain_tool,
        run_graph,
    )

    ledger = Ledger()
    ledger.states["c1"] = CredentialState("expired", ME, DEFINITION)
    tools = [plain_tool(ledger, "a")]
    policy = {"a": guarded("a", "c1")}
    run = run_graph([calls("a")], tools, [guard(ledger, guarded=policy)])

    (payload,) = interrupts(await run.start())
    (item,) = payload["items"]
    assert item["definition_key"] == DEFINITION
    assert _connection(payload)["connect"]["definition_key"] == DEFINITION


# --- Room connection checkpoint ----------------------------------------------------------


def _room_payload(**item: Any) -> dict[str, Any]:
    from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL

    return {
        "type": "auth_required",
        "reason": "auth_needed",
        "items": [
            {
                "resource_type": "tool",
                "resource_id": SERVER,
                "resource_name": ROOM_NEWS_TOOL,
                "tool_names": [ROOM_NEWS_TOOL],
                "credential_id": ACTOR,
                "fixable_by": "me",
                "connect": {"kind": "api_key"},
                **item,
            }
        ],
        "allowed_decisions": ["respond"],
        "attempt": 1,
        "auth_request_id": "0" * 32,
    }


def _room_policy() -> Any:
    return types.SimpleNamespace(
        surface="room_text",
        mode="off",
        minimums=(),
        prohibit_original=False,
        required_detector="common",
    )


def test_room_checkpoint_keeps_a_guard_items_definition_key() -> None:
    from app.conversation_gate.room_connection_checkpoint import checked_room_connection_payload

    payload = _room_payload(definition_key="http_bearer")
    checked = checked_room_connection_payload(_room_policy(), payload, credential_id=ACTOR)
    assert checked["items"][0]["definition_key"] == "http_bearer"
    # Checkpoints stored before connection cards carry no definition.
    plain = checked_room_connection_payload(_room_policy(), _room_payload(), credential_id=ACTOR)
    assert "definition_key" not in plain["items"][0]


@pytest.mark.parametrize("value", [None, "", 3, "bad key", "x" * 81])
def test_room_checkpoint_refuses_a_malformed_definition_key(value: object) -> None:
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.room_connection_checkpoint import checked_room_connection_payload

    with pytest.raises(GateRejected):
        checked_room_connection_payload(
            _room_policy(), _room_payload(definition_key=value), credential_id=ACTOR
        )
