from pathlib import Path

import pytest
from sqlalchemy import select

from app.exceptions import AppError
from app.models.execution_contract import Reservation
from app.skills.intake import evidence
from tests.skill_intake.agent_plan_fixture import scenario
from tests.skill_intake.test_agent_materials import INPUT


@pytest.mark.parametrize(
    ("entry", "status", "code"),
    [
        ("directory", 422, "invalid_material"),
        ("linked_input", 422, "invalid_material"),
        ("linked_parent", 422, "invalid_material"),
        ("multiple_names", 422, "invalid_material"),
        ("unrelated_link", 409, "skill_held"),
        ("changed_contents", 409, "skill_held"),
    ],
)
async def test_quote_rejects_unavailable_files_before_reserving(
    db, client, monkeypatch, tmp_path, entry, status, code
):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    original = Path(tmp_path, skill.storage_path)
    path = original / INPUT
    assert path.is_file()
    if entry == "directory":
        cases.evals = [{"input": "정리", "files": ["inputs"]}]
    elif entry == "linked_input":
        path.rename(path.with_suffix(".txt"))
        path.symlink_to(path.with_suffix(".txt").name)
    elif entry == "linked_parent":
        path.parent.rename(original / "records")
        path.parent.symlink_to("records", target_is_directory=True)
    elif entry == "multiple_names":
        (original / "second.csv").hardlink_to(path)
    elif entry == "unrelated_link":
        (original / "other.csv").symlink_to(INPUT)
    else:
        path.write_text("synthetic changed totals")
    await db.commit()
    url = f"/api/skills/{skill.id}/evaluations/{cases.id}/estimate"
    response = await client.post(url, json={"kind": "agent", "version": 2, "case_indexes": [0]})
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert INPUT not in response.text and str(tmp_path) not in response.text
    assert not await db.scalar(select(Reservation))
    if entry != "directory":
        with pytest.raises(AppError, match="스킬 검사") as check:
            await evidence.verify(db, ctx, skill, required=True)
        assert check.value.code == "skill_held"
