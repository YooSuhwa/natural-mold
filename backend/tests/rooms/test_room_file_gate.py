"""Only checked UTF-8 bytes and names from this exact Room operation may reach a sink."""

from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_files import (
    MAX_ROOM_FILE_BYTES,
    RoomFileScope,
    inspect_room_file,
    require_checked_file,
)
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from tests.authz.d04_support import seed_scope
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


async def _policy(db: AsyncSession, *, enforced: bool = False) -> tuple[GatePolicy, RoomFileScope]:
    await seed_scope(db)
    actor = unit_context(TEST_USER_ID)
    if enforced:
        tenant = await db.get_one(Tenant, actor.tenant_id)
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: ConversationGateConfig(
                web_mode="enforce", prohibit_original=True
            ).model_dump(mode="json"),
            WEB_PUBLISHED_KEY: True,
        }
        await db.flush()
    return await read_room_publication_policy(db, actor.tenant_id), RoomFileScope(
        actor.tenant_id, uuid4(), actor.user_id, "upload", uuid4()
    )


@pytest.mark.parametrize(
    ("filename", "mime", "content", "reason"),
    [
        ("data.png", "image/png", b"text", GateReason.UNSUPPORTED_FIELD),
        ("data.txt", "application/octet-stream", b"text", GateReason.UNSUPPORTED_FIELD),
        ("data.md", "text/markdown; charset=latin1", b"text", GateReason.UNSUPPORTED_FIELD),
        ("a/b.txt", "text/plain", b"text", GateReason.UNSUPPORTED_FIELD),
        (".hidden.txt", "text/plain", b"text", GateReason.UNSUPPORTED_FIELD),
        ("data.txt", "text/plain", b"binary\0content", GateReason.UNSUPPORTED_FIELD),
        ("data.txt", "text/plain", b"%PDF-1.4\n1 0 obj\nendobj", GateReason.UNSUPPORTED_FIELD),
        ("data.txt", "text/plain", b"\xff", GateReason.UNSUPPORTED_FIELD),
        ("data.txt", "text/plain", b"A" * (MAX_ROOM_FILE_BYTES + 1), GateReason.LIMIT_EXCEEDED),
    ],
    ids=(
        "png",
        "wrong-mime",
        "charset",
        "nested",
        "hidden",
        "binary",
        "ascii-pdf",
        "encoding",
        "size",
    ),
)
async def test_refuse_unsupported_or_oversize_material(
    db: AsyncSession, filename: str, mime: str, content: bytes, reason: GateReason
) -> None:
    policy, scope = await _policy(db)
    with pytest.raises(GateRejected) as denied:
        await inspect_room_file(
            policy,
            scope=scope,
            filename=filename,
            media_type=mime,
            content=content,
            direction="ingress",
        )
    assert denied.value.reason == reason


@pytest.mark.parametrize("filename", ["자료 fixture@example.com 회신.md", "fixture@example.com.md"])
async def test_redact_file_before_sealing_exact_bytes_and_destination(
    db: AsyncSession, filename: str
) -> None:
    policy, scope = await _policy(db, enforced=True)
    assert policy.mode == "enforce"
    private = "fixture@example.com"
    checked = await inspect_room_file(
        policy,
        scope=scope,
        filename=filename,
        media_type="text/markdown; charset=utf-8",
        content=f"이메일 {private}".encode(),
        direction="ingress",
    )
    assert checked.media_type == "text/markdown"
    assert private not in checked.filename
    assert checked.filename.endswith(".md")
    assert private.encode() not in checked.content
    assert checked.sha256 == sha256(checked.content).hexdigest()
    require_checked_file(checked, scope=scope, policy=policy, direction="ingress")
    for changed in [
        replace(checked, content=b"other"),
        replace(checked, filename="other.md"),
        replace(checked, sha256="0" * 64),
        replace(checked, scope=replace(scope, room_id=uuid4())),
        replace(checked, scope=replace(scope, actor_id=uuid4())),
        replace(checked, direction="egress"),
    ]:
        with pytest.raises(GateRejected) as denied:
            require_checked_file(changed, scope=scope, policy=policy, direction="ingress")
        assert denied.value.reason == GateReason.INVALID_ADMISSION
