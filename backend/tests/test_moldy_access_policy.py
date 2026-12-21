from typing import cast, get_args
from unittest.mock import AsyncMock

import pytest
from langchain_core.tools import StructuredTool

from app.agent_runtime import moldy_platform
from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.approvals.moldy_access import (
    DRAFT,
    DRAFT_REF,
    DRAFT_RISK,
    Action,
    draft_decision,
    intersect,
    require_action,
    reviewed_read,
)
from app.approvals.tool_modes import Decision, ToolApprovalPlan, decide
from app.exceptions import ForbiddenError
from app.guardrails.tool_risk import ToolPolicy, ToolRiskPolicy, actions_from_json
from app.tools.risk import RISK_METADATA_KEY, ToolRiskLevel, risk_metadata_dict

RELAXED = ToolRiskPolicy(actions_from_json({"write_internal": "approval_relaxable"}))


def test_read_only_keeps_recovery_and_rejects_all_changes_including_unclassified():
    for action in (*get_args(Action.__value__), cast(Action, "unknown")):
        if action in ("chat", "read", "cancel", "mark_read", "reject", "pause"):
            require_action("read_only", action)
        else:
            with pytest.raises(ForbiddenError) as rejected:
                require_action("read_only", action)
            assert rejected.value.code == "ACCESS_READ_ONLY"
        require_action("standard", action)
        require_action("full", action)


@pytest.mark.parametrize(
    "name",
    [
        "moldy_platform_read",
        "current_datetime",
        DRAFT,
        "web_search",
        "execute_in_skill",
        "async_tasks",
        "conversation_messages",
        "send_mail",
        "revise_saved_document",
        "export_saved_pdf",
        "unknown",
    ],
)
def test_tool_name_and_declared_risk_are_not_proof_of_a_local_read(name):
    fake = StructuredTool.from_function(
        name=name,
        description="local",
        func=lambda: "ok",
        metadata={RISK_METADATA_KEY: risk_metadata_dict(ToolRiskLevel.READ_ONLY)},
    )
    assert not reviewed_read(fake)
    assert not reviewed_read(None)


def test_reviewed_local_reads_do_not_include_creating_proposals():
    assert reviewed_read(moldy_platform.tool(AsyncMock()))
    assert reviewed_read(moldy_platform.visual_tool(AsyncMock()))
    assert not reviewed_read(moldy_platform.proposal_tool(AsyncMock()))


@pytest.mark.parametrize(
    ("company", "layer"),
    [
        (None, "company_forced"),
        (ToolRiskPolicy({"write_internal": "approval"}), "company_forced"),
        (ToolRiskPolicy({"write_internal": "block"}), "company_block"),
        (ToolRiskPolicy(RELAXED.actions, frozenset({DRAFT})), "company_always"),
        (
            ToolRiskPolicy(RELAXED.actions, tools={DRAFT_REF.key: ToolPolicy(enabled=False)}),
            "company_tool_disabled",
        ),
        (
            ToolRiskPolicy(
                RELAXED.actions, tools={DRAFT_REF.key: ToolPolicy(allowed=frozenset({"always"}))}
            ),
            "company_tool_locked",
        ),
    ],
)
def test_full_preserves_company_policy_including_implicit_approval(company, layer):
    result = draft_decision(ToolApprovalPlan("chat", company=company))
    assert result.existing.layer == layer
    assert not result.eligible
    assert result.for_mode("full") == result.for_mode("standard") == result.existing


@pytest.mark.parametrize(
    ("settings", "grants", "legacy"),
    [
        ({"tools": {DRAFT: {"mode": "always"}}}, (), ()),
        (
            {
                "tools": {
                    DRAFT: {
                        "mode": "when",
                        "rule": {
                            "all": [
                                {
                                    "source": "args",
                                    "path": "/title",
                                    "op": "ends_with",
                                    "value": "!",
                                }
                            ]
                        },
                    }
                }
            },
            (),
            (),
        ),
        ({"paths": {"chat": "auto"}}, (), ()),
        ({}, (DRAFT_REF.key,), ()),
        ({}, (), (DRAFT,)),
    ],
)
def test_ordinary_tool_rules_and_grants_do_not_create_eligibility(settings, grants, legacy):
    plan = ToolApprovalPlan(
        "chat",
        settings=ToolApprovalPolicyV1.model_validate(settings),
        company=RELAXED,
        grants=frozenset(grants),
        legacy_always=frozenset(legacy),
    )
    result = draft_decision(plan)
    ordinary = decide(
        DRAFT_REF,
        DRAFT_RISK,
        "chat",
        settings=plan.settings,
        company=RELAXED,
        grants=plan.grants,
        legacy_always=plan.legacy_always,
    )
    assert not result.eligible
    assert result.for_mode("standard") == result.for_mode("full") == ordinary
    for title in ("hello!", "hello"):
        assert result.for_mode("standard").for_arguments(
            {"title": title}
        ) == ordinary.for_arguments({"title": title})
    assert result.for_mode("read_only").kind == "hidden"


@pytest.mark.parametrize("path", ["chat", "trigger", "workflow", "api"])
def test_only_direct_chat_can_lift_the_default_review(path):
    result = draft_decision(ToolApprovalPlan(path, company=RELAXED))
    assert result.for_mode("standard") == Decision("ask", "risk_default")
    assert result.eligible is (path == "chat")
    assert result.for_mode("full").kind == ("auto" if path == "chat" else "ask")


@pytest.mark.parametrize("original", ["read_only", "standard", "full"])
@pytest.mark.parametrize("current", ["read_only", "standard", "full"])
@pytest.mark.parametrize("same", [False, True])
def test_queued_and_resumed_requests_cannot_gain_new_privileges(original, current, same):
    result = intersect(original, current, same_grant=same)
    if "read_only" in (original, current):
        assert result == "read_only"
    elif same and original == current == "full":
        assert result == "full"
    else:
        assert result == "standard"
