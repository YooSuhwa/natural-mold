import json
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.dependencies import CurrentUser
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.schemas.skill_builder import JsonValue
from app.services import skill_builder_service
from app.services.skill_builder_errors import SkillBuilderValidationError
from app.services.skill_builder_mutation_scope import SkillBuilderMutationTarget
from app.skills import service as skill_service
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_skill_builder_confirmation_evals import _draft_with_evals


@pytest.mark.usefixtures("legacy_skill_policy")
@pytest.mark.parametrize("case", ["renamed", "inaccessible"])
async def test_invalid_builder_targets_stop_before_writing_the_package(db, tmp_path, case):
    await ensure_unit_scope(
        db, CurrentUser(id=TEST_USER_ID, email="user@example.org", name="테스트")
    )
    context = unit_context(TEST_USER_ID)

    async def save(row=None):
        session = await skill_builder_service.create_session(
            db, context=context, user_request="회의록을 표로 정리해 줘"
        )
        draft = _draft_with_evals()
        if row is not None:
            files = draft["files"]
            assert isinstance(files, list) and isinstance(files[1], dict)
            files[1]["content"] = json.dumps({"evals": [row]})
        await skill_builder_service.save_draft_package(
            db, SkillBuilderMutationTarget(session.id, context), draft
        )
        return session

    with patch.object(skill_service.settings, "data_root", str(tmp_path)):
        row: dict[str, JsonValue] = {"input": "작업", "expected_skill": "notes"}
        if case == "renamed":
            existing = await skill_builder_service.confirm_session(
                db, await save(), context=context
            )
            assert existing.slug == "notes"
        else:
            row["acceptable_alternates"] = ["not-installed"]
        session = await save(row)
        previous_skills = set(await db.scalars(select(Skill.id)))
        previous_sets = set(await db.scalars(select(SkillEvaluationSet.id)))
        previous_files = set(tmp_path.rglob("SKILL.md"))
        with pytest.raises(SkillBuilderValidationError):
            await skill_builder_service.confirm_session(db, session, context=context)
        assert session.status == "review"
        assert set(await db.scalars(select(Skill.id))) == previous_skills
        assert set(await db.scalars(select(SkillEvaluationSet.id))) == previous_sets
        assert set(tmp_path.rglob("SKILL.md")) == previous_files
