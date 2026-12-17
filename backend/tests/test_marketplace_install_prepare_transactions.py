from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.skills import service as skill_service
from tests.test_marketplace_install_evaluation_preparation import (
    _ensure_test_user,
    _latest_audit_event,
    _latest_evaluation_set,
    _published_skill_item,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_marketplace_install_commits_before_auto_prepare(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    await _ensure_test_user(db)
    with patch.object(skill_service.settings, "data_root", str(tmp_path)):
        item = await _published_skill_item(db, tmp_path, include_evals=False)
        await db.commit()

        prepare = AsyncMock(return_value=None)

        async def assert_no_install_transaction(*args, **kwargs) -> None:
            prepare_db = args[0]
            assert isinstance(prepare_db, AsyncSession)
            assert not prepare_db.in_transaction()
            return await prepare(*args, **kwargs)

        with patch(
            "app.routers.marketplace.evaluation_preparation.prepare_installed_skill_evaluation_set",
            side_effect=assert_no_install_transaction,
        ):
            response = await client.post(
                f"/api/marketplace/items/{item.id}/install",
                json={"install_mode": "reuse_or_update"},
            )

    assert response.status_code == 201, response.text
    prepare.assert_awaited_once()


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_marketplace_install_never_prepares_a_model_or_generates_evals(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    await _ensure_test_user(db)
    with patch.object(skill_service.settings, "data_root", str(tmp_path)):
        item = await _published_skill_item(db, tmp_path, include_evals=False)
        await db.commit()

        with (
            patch(
                "app.services.skill_evaluation_set_preparation.build_skill_builder_chat_model",
            ) as model,
            patch(
                "app.services.skill_evaluation_set_preparation.generate_skill_smoke_eval_payload",
            ) as generator,
        ):
            response = await client.post(
                f"/api/marketplace/items/{item.id}/install",
                json={"install_mode": "reuse_or_update"},
            )

    assert response.status_code == 201, response.text
    installed_skill_id = uuid.UUID(response.json()["installed_skill_id"])
    model.assert_not_awaited()
    generator.assert_not_awaited()
    assert await _latest_evaluation_set(db, installed_skill_id) is None


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_marketplace_install_succeeds_when_embedded_preparation_fails(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    await _ensure_test_user(db)
    with patch.object(skill_service.settings, "data_root", str(tmp_path)):
        item = await _published_skill_item(db, tmp_path, include_evals=False)
        await db.commit()

        with patch(
            "app.marketplace.evaluation_preparation.prepare_skill_evaluation_set",
            side_effect=RuntimeError("provider package missing"),
        ):
            response = await client.post(
                f"/api/marketplace/items/{item.id}/install",
                json={"install_mode": "reuse_or_update"},
            )

    assert response.status_code == 201, response.text
    installed_skill_id = uuid.UUID(response.json()["installed_skill_id"])
    assert await _latest_evaluation_set(db, installed_skill_id) is None
    audit_event = await _latest_audit_event(db, "skill_evaluation_set.prepare_failed")
    assert audit_event is not None
    assert audit_event.target_id == str(installed_skill_id)
    assert audit_event.event_metadata is not None
    assert audit_event.event_metadata["status"] == "failed"
    assert audit_event.event_metadata["source_kind"] == "marketplace_import"
    assert audit_event.event_metadata["reason"] == "unexpected_RuntimeError"
