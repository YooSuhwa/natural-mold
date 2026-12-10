"""Return a room-visible profile image after checking the current roster and policy."""

import asyncio
from io import BytesIO
from pathlib import Path
from uuid import UUID

from PIL import Image, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.config import settings
from app.models.room import Room
from app.schemas.room_authors import ParticipantKind
from app.services.agent_image_paths import agent_image_dir, find_agent_avatar_path
from app.services.room_authors import load_room_authors


def _avatar(kind: ParticipantKind, member_id: UUID) -> tuple[bytes, str] | None:
    if kind == "user":
        root = Path(settings.user_avatar_dir).resolve()
        path = root / str(member_id) / "avatar.webp"
    else:
        root = agent_image_dir().resolve()
        path = find_agent_avatar_path(member_id)
        if path is None:
            return None
        path = path.absolute()
    if path.resolve().parent != root / str(member_id) or path.is_symlink():
        return None
    try:
        with Image.open(path, formats=("WEBP", "PNG", "JPEG")) as source:
            if source.width * source.height > 16_000_000:
                return None
            source.thumbnail((160, 160))
            thumbnail = source.convert("RGBA")
            thumbnail.info.clear()
            output = BytesIO()
            thumbnail.save(output, format="WEBP")
            return output.getvalue(), "image/webp"
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


async def read_room_avatar(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    kind: ParticipantKind,
    member_id: UUID,
    *,
    version: str | None = None,
) -> tuple[bytes, str]:
    async def current_ref() -> str:
        directory = await load_room_authors(db, context, room, authz)
        entry = directory.get(kind, member_id)
        if entry is None or entry.avatar_ref is None:
            raise room_not_found()
        if version is not None and not entry.avatar_ref.endswith(f"?v={version}"):
            raise room_not_found()
        return entry.avatar_ref

    before = await current_ref()
    await db.commit()
    avatar = await asyncio.to_thread(_avatar, kind, member_id)
    if avatar is None:
        raise room_not_found()
    if before != await current_ref():
        raise room_not_found()
    return avatar
