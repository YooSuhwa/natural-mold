"""Rooms R18: every reviewed source decision must detect a changed production site."""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from pathlib import Path
from typing import get_args
from uuid import uuid4

import pytest

from app.agent_runtime.identity import (
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.memory_paths import RunPath
from app.approvals.tool_modes import PATHS
from app.authz.tuple_types import RUN_SOURCES
from app.models.approval_request import APPROVAL_SOURCES
from app.models.conversation import DEDICATED_CHAT_SOURCES, ROOM_SOURCE

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.source_inventory import (  # noqa: E402
    SWITCHES,
    differences,
    discover,
    discover_file,
    frontend_inventory,
    read_manifest,
    verify,
)

APP = ROOT / "backend/app"
_, ROWS = read_manifest()
FILES = sorted({key.split("\t", 1)[0] for key, _ in ROWS})


def test_reviewed_matrix_covers_product_code() -> None:
    assert verify(ROOT)
    assert frontend_inventory(ROOT)


def change_expression(source: str, node: ast.AST) -> str:
    # AST offsets are byte offsets, including on lines containing Korean.
    value = (
        node.value
        if isinstance(
            node, (ast.keyword, ast.Return, ast.AnnAssign, ast.Assign, ast.AugAssign, ast.TypeAlias)
        )
        else node
    )
    assert isinstance(value, (ast.expr, ast.pattern))
    assert value.end_lineno is not None and value.end_col_offset is not None
    lines = source.encode().splitlines(keepends=True)
    start = sum(map(len, lines[: value.lineno - 1])) + value.col_offset
    end = sum(map(len, lines[: value.end_lineno - 1])) + value.end_col_offset
    mutated = b"'removed_room_origin_check'"
    # A bare generator used as the only argument owns the call's parentheses.
    if isinstance(value, ast.GeneratorExp):
        mutated = b"(" + mutated + b")"
    raw = source.encode()
    return (raw[:start] + mutated + raw[end:]).decode()


@pytest.mark.parametrize("file", FILES)
def test_each_reviewed_site_detects_removal(file: str) -> None:
    source = (APP / file).read_text()
    sites = discover_file(file, source, SWITCHES)
    counts = Counter(site.key for site in sites)
    for site in sites:
        changed = change_expression(source, site.node)
        # Mutate the product expression in memory, including just one instance
        # when a function checks the same condition twice.
        actual = Counter(s.key for s in discover_file(file, changed, SWITCHES))
        assert actual[site.key] < counts[site.key], site.key


@pytest.mark.parametrize(
    "predicate",
    [
        "Conversation.source.not_in(PRIVATE_CHAT_SOURCES)",
        "conversation.source == 'unknown'",
        "run.run_source == 'CHAT'",
        "cfg.run_path in {'chat', 'channel'}",
        "getattr(cfg, 'run_path', None) == 'future'",
        "cfg.get('run_source') == 'future'",
        "not requires_authority(conversation.source)",
        "conv.source in hidden",
    ],
)
def test_unreviewed_predicate_is_reported_in_new_file(predicate: str) -> None:
    source = (
        "from app.models.conversation import DEDICATED_CHAT_SOURCES as hidden\n"
        f"def future():\n    if {predicate}:\n        return True"
    )
    sites = discover_file("future.py", source)
    assert any(site.expression == predicate for site in sites)
    assert differences([], [s.key for s in sites])


def test_added_indirect_allowlist_and_chat_fallback_are_detected() -> None:
    source = """
PUBLIC = {"ui", "draft"}
def allow(origin, cfg):
    path = cfg.run_path or "chat"
    return origin in PUBLIC
"""
    rows = {s.expression for s in discover_file("future.py", source)}
    assert {"origin in PUBLIC", "cfg.run_path or 'chat'"} <= rows


def test_room_execution_authority_is_discovered_outside_known_files(tmp_path: Path) -> None:
    app = tmp_path / "backend/app"
    app.mkdir(parents=True)
    (app / "future.py").write_text(
        """
from app.authz.room_execution_context import RoomExecutionContext as Execution
from app.authz.room_execution_scope import room_context_for_run as restore
from app.authz import room_execution_scope as scope

async def use(cfg, db, run_id):
    marker = cfg.room_execution
    check = scope.recheck_room_execution_locked
    if marker is not None and isinstance(marker, Execution):
        context = await restore(db, run_id)
        await check(db, context)
        return Execution(context)

def unrelated(marker, check):
    return check(marker) if marker is not None else None
"""
    )
    sites = discover(tmp_path, switches={})
    assert {site.expression for site in sites} == {
        "marker is not None and isinstance(marker, Execution)",
        "restore(db, run_id)",
        "check(db, context)",
        "Execution(context)",
    }
    assert {site.scope for site in sites} == {"use"}


def test_room_authority_operand_polarity_and_sql_filter_slot_require_review() -> None:
    file = "authz/room_execution_actor.py"
    source = """
def evaluate(db, context):
    bypass = not isinstance(context, RoomExecutionContext) and context.archived
    if not room_execution_preflight_current(db, context):
        return None
    return select(Room).where(Room.id == context.room_id)
"""
    original = {site.expression for site in discover_file(file, source)}
    assert "not isinstance(context, RoomExecutionContext) and context.archived" in original
    assert "not room_execution_preflight_current(db, context)" in original
    assert "where: Room.id == context.room_id" in original
    for changed in (
        source.replace("not isinstance", "isinstance"),
        source.replace("if not room_execution", "if room_execution"),
        source.replace("select(Room).where(", "select(Room, "),
    ):
        assert {site.expression for site in discover_file(file, changed)} != original


def test_room_job_capabilities_and_detector_selection_require_review() -> None:
    source = """
GATED_ROOM_RUN_JOB = 'conversation.room.run@v3'
ROOM_TEXT_CONTROL_JOB = 'conversation.room.run@v5'
CHAT_JOBS = (RUN_JOB, *ROOM_JOBS)
def job(detector, marker, present):
    if verified_control_version(marker, present=present):
        return ROOM_TEXT_CONTROL_JOB
    return LEGACY_GATED_ROOM_RUN_JOB if legacy(detector) else GATED_ROOM_RUN_JOB
"""
    initial = [site.key for site in discover_file("future.py", source)]
    for changed in (
        source.replace("run@v3", "run@v2"),
        source.replace("run@v5", "run@v4"),
        source.replace("present=present", "present=False"),
        source.replace("return ROOM_TEXT_CONTROL_JOB", "return ROOM_TEXT_RUN_JOB"),
        source.replace("*ROOM_JOBS", "RUN_JOB"),
        source.replace("if legacy", "if not legacy"),
        source.replace("else GATED_ROOM_RUN_JOB", "else GATED_RUN_JOB"),
    ):
        assert differences(initial, [site.key for site in discover_file("future.py", changed)])


def test_room_text_capability_does_not_follow_an_ordinary_chat_origin() -> None:
    source = """
def worker(policy, cfg):
    if cfg.room_text_only and policy.surface == 'room_text':
        return ROOM_TEXT_RUN_JOB
"""
    expected = [s.key for s in discover_file("future.py", source)]
    assert any("cfg.room_text_only and policy.surface == 'room_text'" in key for key in expected)
    for changed in (
        source.replace(" and ", " or "),
        source.replace("== 'room_text'", "!= 'room_text'"),
        source.replace("ROOM_TEXT_RUN_JOB", "GATED_ROOM_RUN_JOB"),
    ):
        assert differences(expected, [s.key for s in discover_file("future.py", changed)])


def test_changing_combination_reversal_and_sql_membership_requires_review() -> None:
    source = "allow = (conv.source == 'ui' and owner) or Conversation.source.in_({'draft'})"
    original = [site.key for site in discover_file("future.py", source)]
    for changed in (
        source.replace("and owner", "or owner"),
        source.replace("==", "!="),
        source.replace(".in_", ".not_in"),
        source.replace("'draft'", "'room'"),
    ):
        assert differences(original, [s.key for s in discover_file("future.py", changed)])


@pytest.mark.parametrize("identity_mode", ["fixed", "per_user"])
def test_room_conversation_source_preserves_existing_chat_authority_vocabulary(
    identity_mode: str,
) -> None:
    owner, requester, agent = uuid4(), uuid4(), uuid4()
    identity = resolve_agent_run_identity(
        agent_id=agent,
        agent_owner_user_id=owner,
        caller_user_id=requester,
        runtime_name=make_agent_runtime_name(agent),
        identity_mode=identity_mode,
        source=AgentRunSource.CHAT,
    )
    assert identity.credential_subject_user_id == (owner if identity_mode == "fixed" else requester)
    assert ROOM_SOURCE == "room"
    assert ROOM_SOURCE not in DEDICATED_CHAT_SOURCES
    assert identity.source.value in get_args(RunPath)
    assert identity.source.value in PATHS
    assert identity.source.value in APPROVAL_SOURCES
    assert identity.source.name in RUN_SOURCES
    assert ROOM_SOURCE in APPROVAL_SOURCES
    assert ROOM_SOURCE not in PATHS
    assert ROOM_SOURCE not in get_args(RunPath)
    assert ROOM_SOURCE.upper() not in RUN_SOURCES


def test_mcp_delegation_keeps_condition_and_existing_tuple_contract() -> None:
    # FGA is deployed from this DSL; tuple creation, source values and caller
    # comparison are separately inventoried on the Python side.
    model = (APP / "authz/model.fga").read_text()
    mcp = re.search(r"(?ms)^type mcp_server\s+(.*?)(?=^type |^condition )", model)
    assert mcp and "agent with allowed_run_source" in mcp[1]
    condition = re.search(r"condition allowed_run_source\(([^)]+)\)\s*\{([^}]+)\}", model)
    assert condition
    assert condition[1] == "run_source: string, allowed_sources: list<string>"
    assert condition[2].strip() == "run_source in allowed_sources"
