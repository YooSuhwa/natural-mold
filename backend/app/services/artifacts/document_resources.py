"""Only immutable raster images explicitly attached to a document version."""

import asyncio
import base64
import io
import uuid
from pathlib import PurePosixPath

from fastapi import HTTPException
from PIL import Image
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import load_private_attachment
from app.authz.org_context import OrgContext
from app.error_codes import file_not_found
from app.schemas.document_editing import EditorInput, Sha256
from app.services.artifacts import proposals


class ImageResource(EditorInput):
    path: str = Field(min_length=1, max_length=256)
    attachment_id: uuid.UUID
    sha256: Sha256


def raster_type(data: bytes) -> str:
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
            if image.width * image.height > 16_000_000 or not image.format:
                raise ValueError
            mime = Image.MIME[image.format]
            image.verify()
            return mime
    except (ValueError, OSError, KeyError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "BAD_IMAGE_RESOURCE") from exc


async def resolve(
    db: AsyncSession, context: OrgContext, images: list[ImageResource], *, include: bool = False
) -> dict[str, str]:
    from app.services.artifacts.working_copies import read_upload

    results = {}
    remaining = 4 * 1024**2
    for item in images:
        path = PurePosixPath(item.path)
        if (
            path.is_absolute()
            or ".." in path.parts
            or str(path) != item.path
            or item.path in results
            or any(c in item.path for c in ":\\?#%")
        ):
            raise HTTPException(422, "BAD_RESOURCE_PATH")
        upload = await load_private_attachment(db, item.attachment_id, context)
        if not upload or upload.filename != path.name:
            raise file_not_found()
        remaining -= upload.size_bytes
        if remaining < 0:
            raise HTTPException(413, "RESOURCES_TOO_LARGE")
        data = await asyncio.to_thread(read_upload, upload, item.sha256)
        mime = await asyncio.to_thread(raster_type, data)
        results[item.path] = (
            "data:" + mime + ";base64," + base64.b64encode(data).decode() if include else mime
        )
    return results


async def read_resources(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, version_id: uuid.UUID
) -> dict:
    artifact = await proposals.source(db, context, artifact_id)
    version = await proposals.version(db, artifact, version_id)
    images = [
        ImageResource.model_validate(raw)
        for raw in (version.metadata_json or {}).get("resources", [])
    ]
    return await resolve(db, context, images, include=True)


async def retain(db: AsyncSession, version_id: uuid.UUID, images: list[dict]) -> None:
    from app.models.document_editing import DocumentImageLink

    # Both parents must exist before their RLS-protected association is added.
    await db.flush()
    db.add_all(
        DocumentImageLink(version_id=version_id, attachment_id=aid)
        for aid in {uuid.UUID(i["attachment_id"]) for i in images}
    )
    await db.flush()
