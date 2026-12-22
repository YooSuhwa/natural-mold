from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from anyio import Path as AsyncPath
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_purge import AgentPurgeCleanupItem
from app.models.conversation_history import ConversationHistoryManifest
from app.services import agent_purge_cleanup
from app.services.agent_purge_cleanup import process_agent_purge_cleanup
from tests.agent_purge_cleanup_cases import (
    RecordingSaver,
    seed_cleanup_receipt,
    write_outside_file,
)


async def test_unavailable_checkpoint_store_stays_cleanup_pending(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = uuid4()
    receipt, item = await seed_cleanup_receipt(db, "raw_checkpoint", str(conversation_id))
    monkeypatch.setattr(
        agent_purge_cleanup.checkpointer,
        "get_checkpointer",
        lambda: (_ for _ in ()).throw(RuntimeError("offline secret detail")),
    )

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "cleanup_pending"
    stored = await db.get(AgentPurgeCleanupItem, item.id)
    assert stored is not None
    assert (stored.status, stored.attempts, stored.last_error) == (
        "failed",
        1,
        "external cleanup failed",
    )
    assert "offline" not in (result.failure_message or "")


async def test_failed_checkpoint_cleanup_replays_same_item_once(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = uuid4()
    receipt, item = await seed_cleanup_receipt(db, "raw_checkpoint", str(conversation_id))
    item.status = "failed"
    item.attempts = 1
    item.last_error = "external cleanup failed"
    receipt.state = "cleanup_pending"
    await db.commit()
    saver = RecordingSaver()
    monkeypatch.setattr(agent_purge_cleanup.checkpointer, "get_checkpointer", lambda: saver)

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "completed"
    stored = await db.get(AgentPurgeCleanupItem, item.id)
    assert stored is not None
    assert (stored.id, stored.status, stored.attempts) == (item.id, "succeeded", 2)
    assert saver.deleted_threads == [str(conversation_id)]


async def test_checkpoint_cleanup_requires_matching_manifest_digest(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = uuid4()
    receipt, item = await seed_cleanup_receipt(db, "raw_checkpoint", str(conversation_id))
    manifest = await db.scalar(
        select(ConversationHistoryManifest).where(
            ConversationHistoryManifest.conversation_id == conversation_id
        )
    )
    assert manifest is not None
    manifest.canonical_payload_sha256 = "f" * 64
    await db.commit()
    saver = RecordingSaver()
    monkeypatch.setattr(agent_purge_cleanup.checkpointer, "get_checkpointer", lambda: saver)

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "cleanup_pending"
    assert saver.deleted_threads == []
    stored = await db.get(AgentPurgeCleanupItem, item.id)
    assert stored is not None and stored.status == "failed"


async def test_unproven_file_locator_fails_without_removing_bytes(
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    target = write_outside_file(tmp_path)
    receipt, item = await seed_cleanup_receipt(db, "agent_files", str(target))

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "cleanup_pending"
    assert target.read_text(encoding="utf-8") == "conversation-owned bytes"
    stored = await db.get(AgentPurgeCleanupItem, item.id)
    assert stored is not None and stored.status == "failed"


async def test_symlink_escape_fails_without_removing_conversation_bytes(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    receipt, item = await seed_cleanup_receipt(db, "agent_files", "placeholder")
    data_root = tmp_path / "data"
    outside = tmp_path / "conversation-owned"
    target = outside / "artifact.bin"
    link = data_root / "agents" / str(receipt.agent_id_snapshot)
    await AsyncPath(outside).mkdir(parents=True)
    await AsyncPath(target).write_bytes(b"must survive")
    await AsyncPath(link.parent).mkdir(parents=True)
    await AsyncPath(link).symlink_to(outside, target_is_directory=True)
    locator = str(link.absolute())
    item.locator = locator
    item.locator_sha256 = sha256(locator.encode()).hexdigest()
    await db.commit()
    monkeypatch.setattr(agent_purge_cleanup, "runtime_data_dir", lambda: data_root)

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "cleanup_pending"
    assert await AsyncPath(target).read_bytes() == b"must survive"
    assert await AsyncPath(link).is_symlink()


def _avatar_folder(root: Path, agent_id: object) -> dict[str, Path]:
    folder = root / str(agent_id)
    (folder / ".previews").mkdir(parents=True)
    paths = {
        "render": folder / f"render-{uuid4()}.png",
        "avatar": folder / "avatar.png",
        "builder": folder / "avatar.builder.webp",
        "preview": folder / ".previews" / "agent-x.webp",
        "other": folder / "notes.txt",
    }
    for path in paths.values():
        path.write_bytes(b"image")
    return paths


@pytest.mark.parametrize("shared", [True, False], ids=["same-root", "separate-roots"])
def test_purge_collects_every_owned_image_and_previews_only_outside_the_files_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared: bool
) -> None:
    from app.services import agent_purge_relational

    agent_id = uuid4()
    images = tmp_path / "agents"
    files_root = (images if shared else tmp_path / "runtime" / "agents") / str(agent_id)
    monkeypatch.setattr(agent_purge_relational, "agent_image_dir", lambda: images)
    paths = _avatar_folder(images, agent_id)
    collected = agent_purge_relational._agent_image_locators(agent_id, files_root.absolute())
    expected = {paths["render"], paths["avatar"], paths["builder"]}
    if not shared:
        expected.add(paths["preview"].parent)
    assert {Path(locator) for locator in collected} == {path.absolute() for path in expected}


async def test_purge_cleanup_removes_render_files_avatars_and_previews_only(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt, item = await seed_cleanup_receipt(db, "agent_image", "placeholder")
    images = tmp_path / "agents"
    monkeypatch.setattr(agent_purge_cleanup, "agent_image_dir", lambda: images)
    paths = _avatar_folder(images, receipt.agent_id_snapshot)
    targets = [paths["render"], paths["avatar"], paths["builder"], paths["preview"].parent]
    item.locator = str(targets[0].absolute())
    item.locator_sha256 = sha256(item.locator.encode()).hexdigest()
    for target in targets[1:]:
        locator = str(target.absolute())
        db.add(
            AgentPurgeCleanupItem(
                receipt_id=receipt.id,
                kind="agent_image",
                locator=locator,
                locator_sha256=sha256(locator.encode()).hexdigest(),
            )
        )
    await db.commit()

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "completed"
    assert not any(target.exists() for target in targets)
    assert paths["other"].read_bytes() == b"image"


async def test_purge_cleanup_refuses_an_image_name_the_server_did_not_create(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt, item = await seed_cleanup_receipt(db, "agent_image", "placeholder")
    images = tmp_path / "agents"
    monkeypatch.setattr(agent_purge_cleanup, "agent_image_dir", lambda: images)
    paths = _avatar_folder(images, receipt.agent_id_snapshot)
    item.locator = str(paths["other"].absolute())
    item.locator_sha256 = sha256(item.locator.encode()).hexdigest()
    await db.commit()

    result = await process_agent_purge_cleanup(db, receipt.id)
    await db.commit()

    assert result.state == "cleanup_pending"
    assert paths["other"].read_bytes() == b"image"
