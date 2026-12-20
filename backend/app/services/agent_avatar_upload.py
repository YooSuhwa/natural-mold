from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import uuid
from datetime import datetime
from io import BytesIO
from pathlib import Path

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.error_codes import agent_not_found
from app.exceptions import AppError, ConflictError, ValidationError
from app.models.agent import Agent
from app.schemas.agent import AgentImageUploadResponse
from app.schemas.office_appearance import OfficeAppearance
from app.schemas.office_appearance_catalog import CAPTURE_VERSION
from app.services.agent_image_paths import (
    IMAGE_SOURCE_3D,
    IMAGE_SOURCE_GENERATED,
    agent_image_dir,
    build_agent_image_url,
    render_file_name,
    resolve_agent_image_path,
)
from app.services.tenants.versioning import bump_timestamp, etag, require_current_version

logger = logging.getLogger(__name__)

AVATAR_SIZE = 512
MAX_AVATAR_BYTES = 2 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COLOR_TYPES = (2, 6)


def require_upload_enabled() -> None:
    if not settings.agent_avatar_upload_enabled:
        raise AppError(
            "AVATAR_UPLOAD_DISABLED", "아바타 이미지 저장을 잠시 사용할 수 없습니다.", status=503
        )


def require_capture_version(capture_version: int) -> None:
    if not 1 <= capture_version <= CAPTURE_VERSION:
        raise ValidationError("CAPTURE_VERSION_UNSUPPORTED", "지원하지 않는 캡처 규격입니다.")


async def read_upload(file: UploadFile) -> bytes:
    contents = await file.read(MAX_AVATAR_BYTES + 1)
    if len(contents) > MAX_AVATAR_BYTES:
        raise AppError("AVATAR_TOO_LARGE", "아바타 이미지는 2MB 이하여야 합니다.", status=413)
    return contents


def _invalid(message: str = "512×512 불투명 PNG만 저장할 수 있습니다.") -> ValidationError:
    return ValidationError("AVATAR_IMAGE_INVALID", message)


def _opaque_rgb(contents: bytes) -> Image.Image:
    if len(contents) < 33 or not contents.startswith(_PNG_SIGNATURE) or contents[12:16] != b"IHDR":
        raise _invalid()
    width, height, depth, color = struct.unpack(">IIBB", contents[16:26])
    if (width, height) != (AVATAR_SIZE, AVATAR_SIZE) or depth != 8:
        raise _invalid()
    if color not in _PNG_COLOR_TYPES:
        raise _invalid()
    try:
        with Image.open(BytesIO(contents), formats=("PNG",)) as source:
            source.load()
            if source.size != (AVATAR_SIZE, AVATAR_SIZE) or "transparency" in source.info:
                raise _invalid()
            if source.mode == "RGBA":
                if source.getchannel("A").getextrema()[0] != 255:
                    raise _invalid()
            elif source.mode != "RGB":
                raise _invalid()
            image = source.convert("RGB")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError) as error:
        raise _invalid() from error
    image.info.clear()
    return image


def reencode_avatar(contents: bytes) -> bytes:
    image = _opaque_rgb(contents)
    output = BytesIO()
    image.save(output, format="PNG")
    encoded = output.getvalue()
    with Image.open(BytesIO(encoded), formats=("PNG",)) as check:
        same = check.convert("RGB").tobytes() == image.tobytes()
    if not same:
        logger.error("Avatar re-encoding changed pixel values")
        raise AppError("AVATAR_REENCODE_FAILED", "아바타 이미지를 저장하지 못했습니다.", status=500)
    return encoded


async def validated_png(file: UploadFile) -> bytes:
    contents = await read_upload(file)
    return await asyncio.to_thread(reencode_avatar, contents)


def _write_temp(directory: Path, contents: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    temp = directory / f".upload-{uuid.uuid4()}.tmp"
    temp.write_bytes(contents)
    return temp


def _move(source: Path, target: Path) -> None:
    source.replace(target)


def _discard(path: Path) -> None:
    path.unlink(missing_ok=True)


def protected_image(agent: Agent) -> bool:
    if agent.image_source == IMAGE_SOURCE_GENERATED:
        return True
    if agent.image_source is not None:
        return False
    return resolve_agent_image_path(agent.image_path, agent_id=agent.id) is not None


def _conflict_checks(
    agent: Agent,
    *,
    if_match: str | None,
    appearance_version: int,
    capture_version: int,
    replace_generated: bool,
) -> None:
    require_current_version(agent.updated_at, if_match)
    if appearance_version != agent.office_appearance_version:
        raise ConflictError(
            "OFFICE_APPEARANCE_CONFLICT", "외형이 변경됐습니다. 최신 모습을 확인해 주세요."
        )
    if (
        agent.image_appearance_version == appearance_version
        and agent.image_capture_version is not None
        and capture_version < agent.image_capture_version
    ):
        raise ConflictError("CAPTURE_VERSION_STALE", "더 새로운 규격의 이미지가 이미 있습니다.")
    if not replace_generated and protected_image(agent):
        raise ConflictError("GENERATED_IMAGE_KEPT", "기존 이미지를 유지했습니다.")


async def replace_agent_image(
    db: AsyncSession,
    agent_id: uuid.UUID,
    tenant_id: uuid.UUID,
    contents: bytes,
    *,
    if_match: str | None,
    appearance_version: int,
    capture_version: int,
    replace_generated: bool,
) -> AgentImageUploadResponse:
    directory = agent_image_dir() / str(agent_id)
    temp = await asyncio.to_thread(_write_temp, directory, contents)
    try:
        agent = await db.scalar(
            select(Agent)
            .where(Agent.id == agent_id, Agent.tenant_id == tenant_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if agent is None:
            raise agent_not_found()
        _conflict_checks(
            agent,
            if_match=if_match,
            appearance_version=appearance_version,
            capture_version=capture_version,
            replace_generated=replace_generated,
        )
        target = directory / render_file_name()
        await asyncio.to_thread(_move, temp, target)
        previous: datetime = agent.updated_at
        agent.previous_image_path = agent.image_path
        agent.image_path = str(target)
        agent.image_source = IMAGE_SOURCE_3D
        agent.image_appearance_version = appearance_version
        agent.image_capture_version = capture_version
        agent.updated_at = bump_timestamp(previous).replace(tzinfo=None)
        current = agent.updated_at
        await db.commit()
    finally:
        await asyncio.to_thread(_discard, temp)
    return AgentImageUploadResponse(
        image_url=build_agent_image_url(
            agent_id, updated_at=current, image_path=str(target), image_source=IMAGE_SOURCE_3D
        ),
        image_source=IMAGE_SOURCE_3D,
        image_appearance_version=appearance_version,
        image_capture_version=capture_version,
        image_etag=etag(current),
        previous_image_etag=etag(previous),
        updated_at=current,
        previous_updated_at=previous,
    )


def builder_upload_dir(session_id: uuid.UUID) -> Path:
    return agent_image_dir() / "_builder" / str(session_id)


def parse_builder_appearance(raw: str) -> OfficeAppearance:
    try:
        appearance = OfficeAppearance.model_validate_json(raw)
    except ValueError as error:
        raise ValidationError(
            "AVATAR_APPEARANCE_INVALID", "외형 값이 올바르지 않습니다."
        ) from error
    return appearance.model_copy(update={"tint": appearance.tint.lower()})


def _claim_record(meta: Path, temp: Path, record: str) -> None:
    try:
        os.link(temp, meta)
    except FileExistsError:
        if meta.read_text(encoding="utf-8") != record:
            raise ConflictError(
                "AVATAR_UPLOAD_CONFLICT", "같은 카드에 다른 외형이 이미 저장됐습니다."
            ) from None


def _store_builder_upload(directory: Path, name: str, contents: bytes, record: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    image_temp = directory / f".{name}-{uuid.uuid4()}.png.tmp"
    meta_temp = directory / f".{name}-{uuid.uuid4()}.json.tmp"
    try:
        image_temp.write_bytes(contents)
        meta_temp.write_text(record, encoding="utf-8")
        _claim_record(directory / f"{name}.json", meta_temp, record)
        image_temp.replace(directory / f"{name}.png")
    finally:
        image_temp.unlink(missing_ok=True)
        meta_temp.unlink(missing_ok=True)


async def store_builder_avatar(
    session_id: uuid.UUID,
    card_id: uuid.UUID,
    proposal_revision: int,
    appearance: OfficeAppearance,
    capture_version: int,
    contents: bytes,
) -> str:
    name = f"{card_id}-r{proposal_revision}"
    record = json.dumps(
        {"appearance": appearance.model_dump(), "capture_version": capture_version},
        sort_keys=True,
        ensure_ascii=False,
    )
    await asyncio.to_thread(
        _store_builder_upload, builder_upload_dir(session_id), name, contents, record
    )
    return name
