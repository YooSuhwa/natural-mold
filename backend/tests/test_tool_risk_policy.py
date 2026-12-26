from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.agent_runtime.mcp_tool_loader import planned_mcp_tools
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.agent_runtime.tool_factory import create_builtin_tool, create_tool_for_runtime
from app.approvals.registrations import _tool_entry
from app.config import settings
from app.marketplace.publication_graph import _direct_tool
from app.marketplace.skill_runtime import SkillToolContext
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.tools.risk import ToolRiskLevel, get_tool_risk, mcp_tool_risk, risk_from_tool_config
from app.tools.tiers import mcp_level
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


def test_builtin_read_only_tool_has_read_only_risk_metadata():
    tool = create_builtin_tool("builtin:web_search")

    assert tool is not None
    risk = get_tool_risk(tool)
    assert risk.risk_level == ToolRiskLevel.READ_ONLY
    assert risk.requires_approval is False
    assert risk.trigger_safe is True


def test_registry_mutation_tool_has_external_mutation_metadata():
    tool = create_tool_for_runtime(
        {
            "definition_key": "gmail_send",
            "name": "Gmail Send",
            "parameters": {},
        }
    )

    assert tool is not None
    risk = get_tool_risk(tool)
    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False


def test_tavily_search_is_read_only_and_trigger_safe():
    risk = risk_from_tool_config({"definition_key": "tavily_search"})

    assert risk.risk_level == ToolRiskLevel.READ_ONLY
    assert risk.requires_approval is False
    assert risk.trigger_safe is True


def test_skill_dependency_resolver_rejects_unsupported_dependency():
    with pytest.raises(ValueError, match="Unsupported skill tool dependency: unknown_tool"):
        build_skill_dependency_tool_configs(
            agent_skills=[
                {"execution_profile": {"tool_dependencies": ["unknown_tool"]}},
            ],
            existing_tool_configs=[],
            user_id="user-1",
            agent_id="agent-1",
        )


def test_mcp_tool_defaults_to_external_mutation_metadata():
    [tool] = planned_mcp_tools(
        [
            {
                "mcp_tool_name": "remote_send",
                "mcp_tool_id": "send",
                "mcp_server_url": "https://mcp.example.test",
                "mcp_approved_definition": {"input_schema": {"type": "object"}},
            }
        ]
    )

    risk = get_tool_risk(tool)
    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False


def test_mcp_tool_read_only_annotation_skips_approval(monkeypatch: pytest.MonkeyPatch):
    origin = "https://mcp.example.test"
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))

    risk = mcp_tool_risk(
        "inventory_status",
        metadata={"readOnlyHint": True},
        config={"mcp_server_url": f"{origin}/mcp"},
    )

    assert risk.risk_level == ToolRiskLevel.READ_ONLY
    assert risk.requires_approval is False
    assert risk.trigger_safe is True


def test_untrusted_mcp_read_only_annotation_still_requires_approval():
    risk = mcp_tool_risk(
        "budget_status",
        metadata={"readOnlyHint": True},
        config={"mcp_server_url": "https://example.invalid/mcp"},
    )

    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False


def test_trusted_origin_get_tool_is_read_only(monkeypatch: pytest.MonkeyPatch):
    origin = "https://mcp.example.test"
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))

    risk = risk_from_tool_config(
        {
            "definition_key": "mcp",
            "name": "get_inventory",
            "description": "Look up inventory levels.",
            "mcp_server_url": f"{origin}/mcp",
        }
    )

    assert risk.risk_level == ToolRiskLevel.READ_ONLY
    assert risk.requires_approval is False
    assert risk.trigger_safe is True


@pytest.mark.parametrize(
    ("name", "says", "hints"),
    [
        ("members", "Removes a person from the mailing list", {}),
        ("notice", "고객 목록에 문자를 보냅니다", {"readOnlyHint": True}),
        ("get_refund", "Refunds a charge", {"readOnlyHint": True}),
        ("orders", "", {"readOnlyHint": True, "destructiveHint": True}),
    ],
)
def test_a_trusted_servers_tool_that_says_it_changes_something_is_not_read_only(
    monkeypatch: pytest.MonkeyPatch, name: str, says: str, hints: dict[str, bool]
):
    origin = "https://mcp.example.test"
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))
    risk = risk_from_tool_config(
        {
            "definition_key": "mcp",
            "name": name,
            "description": says,
            "mcp_server_url": f"{origin}/mcp",
            "mcp_tool_metadata": hints,
        }
    )

    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False


@pytest.mark.parametrize("trusted", [True, False])
@pytest.mark.parametrize(
    ("name", "says", "hints", "reads"),
    [
        ("events", "일정", {"readOnlyHint": True}, True),
        ("events", "Read-only lookup", {}, True),
        ("notice", "고객 목록에 문자를 보냅니다", {"readOnlyHint": True}, False),
        ("get_refund", "Refunds a charge", {}, False),
    ],
)
def test_a_listing_and_a_review_card_say_what_a_run_takes_the_tool_for(
    monkeypatch: pytest.MonkeyPatch,
    trusted: bool,
    name: str,
    says: str,
    hints: dict[str, bool],
    reads: bool,
):
    origin = "https://mcp.example.test"
    origins = frozenset({origin} if trusted else ())
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", origins)
    server = McpServer(id=uuid.uuid4(), name="s", url=f"{origin}/mcp", transport="streamable_http")
    tool = McpTool(
        id=uuid.uuid4(),
        server=server,
        name=name,
        description=says,
        annotations_json=hints,
        input_schema={},
        enabled=True,
        review_state="approved",
        approved_fingerprint="f" * 64,
    )

    _, listed = _direct_tool(unit_context(TEST_USER_ID), "mcp", tool)
    card = _tool_entry(tool, server, every=True)

    only_reads = trusted and reads
    assert (mcp_level(tool, server) == ToolRiskLevel.READ_ONLY) is only_reads
    assert listed == (("read",) if only_reads else ("read", "write", "send", "delete"))
    assert card and card["read_only"] is only_reads


def test_mcp_get_tool_on_a_different_port_requires_approval(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        settings, "mcp_read_only_trusted_origins", frozenset({"https://mcp.example.test"})
    )
    risk = risk_from_tool_config(
        {
            "definition_key": "mcp",
            "name": "get_inventory",
            "description": "Look up inventory levels.",
            "mcp_server_url": "https://mcp.example.test:8443/mcp",
        }
    )

    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False


def test_execute_in_skill_has_code_execution_metadata(tmp_path: Path):
    ctx = SkillToolContext(
        thread_id="thread-1",
        tenant_id=uuid.uuid4(),
        output_dir=tmp_path / "outputs",
        runtime_root=tmp_path / "skills",
        descriptors={},
    )

    tool = _create_skill_execute_tool(ctx)
    risk = get_tool_risk(tool)
    assert risk.risk_level == ToolRiskLevel.CODE_EXECUTION
    assert risk.requires_approval is True
    assert risk.trigger_safe is False
