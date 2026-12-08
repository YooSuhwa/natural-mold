"""Only admission, accepted proposals and grounded consolidation may create a memory row."""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
# Constructors and SQLAlchemy bulk writes both bypass admission at the API boundary.
ALLOWED = {
    "MemoryRecord": {
        ("services/memory_service.py", "create_memory_record"),
        ("services/memory_service.py", "approve_memory_proposal"),
        ("services/memory_consolidation.py", "apply_proposal"),
    },
    "create_memory_record": {("services/memory_writes.py", "write_memory")},
    "delete(MemoryRecord)": {("services/memory_lifecycle.py", "purge_records")},
}


def _writes(source: str) -> list[tuple[str, str, int]]:
    tree = ast.parse(source)
    aliases = {
        name.asname: name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for name in node.names
        if name.asname
    }

    def symbol(node: ast.expr) -> str:
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        return node.attr if isinstance(node, ast.Attribute) else ""

    writes = []

    def visit(node: ast.AST, owner: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            owner = node.name
        if isinstance(node, ast.Call):
            name = symbol(node.func)
            if (
                name in {"insert", "delete"}
                and node.args
                and symbol(node.args[0]) == "MemoryRecord"
            ):
                name += "(MemoryRecord)"
            if name in ALLOWED or name == "insert(MemoryRecord)":
                writes.append((owner, name, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(tree, "<module>")
    return writes


@pytest.mark.parametrize(
    ("source", "operation"),
    [
        ("from app.models.memory import MemoryRecord as Row\nRow()", "MemoryRecord"),
        ("import sqlalchemy as sa\nsa.insert(models.MemoryRecord)", "insert(MemoryRecord)"),
        (
            "from sqlalchemy import delete as drop\ndrop(models.MemoryRecord)",
            "delete(MemoryRecord)",
        ),
        ("memory_service.create_memory_record(db)", "create_memory_record"),
    ],
)
def test_detects_direct_writes(source: str, operation: str) -> None:
    assert [name for _, name, _ in _writes(source)] == [operation]


def test_application_memory_writes_go_through_admission_or_approved_lifecycle() -> None:
    violations = []
    for path in APP.rglob("*.py"):
        source = path.read_text()
        if "MemoryRecord" not in source and "create_memory_record" not in source:
            continue
        relative = path.relative_to(APP).as_posix()
        for owner, operation, line in _writes(source):
            if (relative, owner) not in ALLOWED.get(operation, set()):
                violations.append(f"{relative}:{line} {owner} uses {operation}")
    assert not violations, violations
