from __future__ import annotations

import csv
import uuid
from pathlib import Path
from time import process_time
from typing import Literal

import pytest

from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.tools import wording
from app.tools.risk import ToolRiskLevel as Level
from app.tools.tiers import base_tier, builtin_tier, mcp_tier, skill_tier, tool_tier

CASES = Path(__file__).with_name("tool_tiers.csv")


@pytest.mark.parametrize(
    ("level", "name", "expected"),
    [
        (Level.READ_ONLY, "read_report", 0),
        (Level.WRITE_INTERNAL, "draft_note", 1),
        (Level.EXTERNAL_MUTATION, "sync_calendar", 2),
        (Level.READ_ONLY, "bulk_read", 2),
        (Level.READ_ONLY, "exportAll", 2),
        (Level.READ_ONLY, "download_contacts", 2),
        (Level.CODE_EXECUTION, "run", 3),
        (Level.UNKNOWN, "read", 3),
        (Level.EXTERNAL_MUTATION, "gmail_send", 3),
        (Level.EXTERNAL_MUTATION, "google_chat_message", 3),
        (Level.EXTERNAL_MUTATION, "send_mail", 3),
        (Level.EXTERNAL_MUTATION, "postMessage", 3),
        (Level.WRITE_INTERNAL, "charge_card", 3),
        (Level.EXTERNAL_MUTATION, "publish", 3),
        (Level.WRITE_INTERNAL, "delete_draft", 3),
        (Level.WRITE_INTERNAL, "grant_permission", 3),
        (Level.READ_ONLY, "결제", 3),
    ],
)
def test_catalog_operation_risk(level: Level, name: str, expected: int) -> None:
    assert base_tier(level, name) == expected


def test_a_tool_is_judged_by_what_it_says_it_does() -> None:
    with CASES.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    wrong = [
        f"{row['tier']} -> {tier} | {row['name']} | {row['description']}"
        for row in rows
        if (tier := base_tier(Level.EXTERNAL_MUTATION, row["name"], description=row["description"]))
        != int(row["tier"])
    ]
    assert not wrong, "사례의 등급이 달라졌습니다(기대값 -> 판정).\n" + "\n".join(wrong)


def test_a_text_too_long_to_read_is_tier_three(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = "Reads one row of the report. "
    assert base_tier(Level.READ_ONLY, "get_row", description=reads * 300) == 0
    monkeypatch.setattr(wording, "_sentences", lambda _: pytest.fail("긴 설명을 읽었습니다."))
    long = reads * 400 + "Then deletes the report."
    assert base_tier(Level.READ_ONLY, "get_row", description=long) == 3


@pytest.mark.parametrize(
    "unit",
    [
        "가 나 ",
        "가",
        "메일을 가 ",
        "주문을 가 나 ",
        "삭제, ",
        "send a b c ",
        "allows a b to ",
        "is a ",
        "run it&",
        "make a public anyone-",
        "명령어",
        "역할을",
        "권한을 주고 ",
        "삭제가 가능 ",
    ],
)
def test_the_time_to_read_a_text_grows_with_its_length(unit: str) -> None:
    """Each request that lists tools reads them, so a rule must not start over at every letter."""

    def cost(length: int) -> float:
        text, took = (unit * length)[:length], []
        for _ in range(3):
            start = process_time()
            wording._acts("tool", text)
            took.append(process_time() - start)
        return min(took)

    assert cost(wording.LONGEST) < 40 * cost(wording.LONGEST // 10)


def test_legacy_rows_and_builtin_tiers() -> None:
    assert builtin_tier("web_search").effective_tier == 0
    assert builtin_tier("write_file").effective_tier == 1
    assert builtin_tier("execute").effective_tier == 3
    assert builtin_tier("execute_in_skill").effective_tier == 3
    assert builtin_tier("unrecognized").effective_tier == 3
    assert tool_tier(Tool(name="Imported", definition_key="unregistered")).effective_tier == 3
    assert (
        tool_tier(
            Tool(name="Report", definition_key="http_request", parameters={"method": "DELETE"})
        ).effective_tier
        == 3
    )


def test_later_definition_change_can_raise_but_never_silently_lower() -> None:
    server = McpServer(url="https://one.example/mcp", transport="http")
    tool = McpTool(name="draft", risk_tier=2, annotations_json={"destructiveHint": True})
    assert mcp_tier(tool, server).effective_tier == 3
    tool.risk_tier_fingerprint = mcp_tier(tool, server).tool_fingerprint
    assert mcp_tier(tool, server).effective_tier == 2
    tool.input_schema = {"properties": {"content": {"type": "string"}}}
    assert mcp_tier(tool, server).effective_tier == 3
    tool.risk_tier_fingerprint = mcp_tier(tool, server).tool_fingerprint
    server.url = "https://two.example/mcp"
    assert mcp_tier(tool, server).effective_tier == 3
    tool.annotations_json = {"readOnlyHint": True}
    assert mcp_tier(tool, server).effective_tier == 2
    tool.risk_tier = 3
    tool.description = "New action"
    assert mcp_tier(tool, server).effective_tier == 3


def test_tool_fingerprint_includes_registration_and_destination() -> None:
    tool = Tool(
        name="Import", definition_key="http_request", parameters={"url": "https://one.example"}
    )
    first = tool_tier(tool)
    tool.parameters = {"url": "https://two.example"}
    second = tool_tier(tool)
    assert first.tool_fingerprint != second.tool_fingerprint
    tool.name = "Revised"
    assert second.tool_fingerprint != tool_tier(tool).tool_fingerprint


def test_skill_fingerprint_checks_real_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.tools.tiers.resolve_company_data_path", lambda *_: tmp_path)
    skill = Skill(id=uuid.uuid4(), name="Package", kind="package", storage_path="skills/test")
    script = tmp_path / "report.py"
    script.write_text("print(1)")
    first = skill_tier(skill)
    script.write_text("print(2)")
    assert first.effective_tier == 3
    assert skill_tier(skill).tool_fingerprint != first.tool_fingerprint
    skill.storage_path = None
    assert not skill_tier(skill).tool_fingerprint


@pytest.mark.parametrize("path", ["chat", "trigger"])
def test_level_agent_conversation_and_server_cannot_preapprove_tier_three(
    path: Literal["chat", "trigger"],
) -> None:
    from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
    from app.approvals.tool_modes import decide, grantable
    from app.guardrails.tool_risk import ToolPolicy, ToolRiskPolicy
    from app.tools.keys import ToolRef

    server = "mcp_server:one"
    ref = ToolRef("mcp:one", "send_mail", server)
    settings = ToolApprovalPolicyV1.model_validate({"tools": {ref.key: {"mode": "never"}}})
    company = ToolRiskPolicy(
        {"external_mutation": "allow"},
        tools={
            server: ToolPolicy(default_mode="never", allowed=frozenset({"never"})),
            ref.key: ToolPolicy(default_mode="never"),
        },
    )
    decision = decide(
        ref,
        Level.EXTERNAL_MUTATION,
        path,
        settings=settings,
        company=company,
        grants=frozenset({ref.key}),
    )
    assert decision.kind == "ask"
    assert not grantable(ref, Level.EXTERNAL_MUTATION, settings=settings, company=company)


def test_a_raised_internal_operation_stays_at_three_and_needs_fresh_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.approvals.tool_modes import decide
    from app.guardrails.tool_risk import ToolPolicy, ToolRiskPolicy
    from app.tools.domain import ToolDefinition
    from app.tools.keys import ToolRef
    from app.tools.registry import registry

    definition = ToolDefinition(
        key="tier_fixture",
        display_name="Draft",
        description="Save a draft",
        risk_level=Level.WRITE_INTERNAL,
    )
    monkeypatch.setitem(registry._items, definition.key, definition)
    tool = Tool(definition_key=definition.key, name="Draft", risk_tier=3)
    before = tool_tier(tool)
    assert (before.base_tier, before.effective_tier) == (1, 3)
    policy = ToolRiskPolicy(
        {},
        tools={
            "tool:one": ToolPolicy(
                preapprove_tier3=True, preapproved_fingerprint=before.tool_fingerprint
            )
        },
    )
    reviewed = ToolRef("tool:one", "Draft", **before.config())
    assert (
        decide(reviewed, Level.WRITE_INTERNAL, "chat", settings=None, company=policy).kind == "auto"
    )
    definition.description = "Save a shared draft"
    after = tool_tier(tool)
    changed = ToolRef("tool:one", "Draft", **after.config())
    assert (after.base_tier, after.effective_tier) == (1, 3)
    assert (
        decide(changed, Level.WRITE_INTERNAL, "chat", settings=None, company=policy).kind == "ask"
    )
    tool.risk_tier = 2
    assert tool_tier(tool).effective_tier == 2
    definition.risk_level = Level.UNKNOWN
    assert tool_tier(tool).effective_tier == 3


@pytest.mark.parametrize("kind", ["mcp", "tool", "provider"])
@pytest.mark.parametrize("level", [Level.READ_ONLY, Level.WRITE_INTERNAL, Level.EXTERNAL_MUTATION])
def test_a_higher_tier_never_lifts_a_company_block(kind: str, level: Level) -> None:
    from app.guardrails.tool_risk import ToolRiskPolicy
    from app.tools.keys import ToolRef

    policy = ToolRiskPolicy({"external_mutation": "block"})
    refs = [ToolRef(f"{kind}:one", "Draft", effective_tier=tier) for tier in range(4)]
    blocked = [policy.blocks(ref, level) for ref in refs]
    assert blocked == sorted(blocked) and blocked[2:] == [True, True]


@pytest.mark.parametrize("tier", [2, 3])
def test_company_block_applies_to_the_action_and_the_assigned_tier(tier: int) -> None:
    from app.approvals.tool_modes import decide
    from app.guardrails.tool_risk import ToolRiskPolicy
    from app.tools.keys import ToolRef

    elevated = ToolRef("tool:one", "Draft", effective_tier=tier)
    policy = ToolRiskPolicy({"external_mutation": "block"})
    assert policy.blocks(elevated, Level.WRITE_INTERNAL)
    assert (
        decide(elevated, Level.WRITE_INTERNAL, "chat", settings=None, company=policy).kind
        == "hidden"
    )
    lowered = ToolRef("tool:two", "Draft", effective_tier=0)
    assert policy.blocks(lowered, Level.EXTERNAL_MUTATION)
    assert (
        decide(lowered, Level.EXTERNAL_MUTATION, "chat", settings=None, company=policy).kind
        == "hidden"
    )
