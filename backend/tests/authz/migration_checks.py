"""Read the check constraints that the migrations leave in the database."""

from pathlib import Path
from unittest.mock import MagicMock, patch

from alembic.script import ScriptDirectory

SCRIPTS = ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))


def latest_check(name: str) -> str:
    """Return the expression that the newest migration creating the constraint gives it."""
    for revision in SCRIPTS.walk_revisions():
        if name not in Path(revision.path).read_text():
            continue
        op = MagicMock()
        with patch.object(revision.module, "op", op):
            revision.module.upgrade()
        batch = op.batch_alter_table.return_value.__enter__.return_value
        for target in (op, batch):
            for call in target.create_check_constraint.call_args_list:
                if call.args[0] == name:
                    return " ".join(call.args[-1].split())
    raise AssertionError(f"No migration creates {name}")
