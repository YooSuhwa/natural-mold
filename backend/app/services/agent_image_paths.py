from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import settings
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.services.tenants.versioning import utc_timestamp

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
IMAGE_SOURCE_3D = "3d"
IMAGE_SOURCE_GENERATED = "generated"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_RENDER_NAME = re.compile(rf"render-{_UUID}\.png")
_BUILDER_RENDER_NAME = re.compile(rf"({_UUID})-[0-9a-f]{{16}}")


def _backend_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _dedupe(paths: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    unique: list[Path] = []
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _configured_dir(value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return (_backend_root() / path).resolve()


def _data_root_candidates() -> list[Path]:
    raw = Path(settings.data_root)
    candidates = [raw] if raw.is_absolute() else [(_backend_root() / raw).resolve(), raw.resolve()]
    return _dedupe(candidates)


def _stored_path_candidates(value: str) -> list[Path]:
    raw = Path(value)
    if raw.is_absolute():
        return [raw]

    candidates: list[Path] = [raw.resolve(), (_backend_root() / raw).resolve()]
    for data_root in _data_root_candidates():
        candidates.append((data_root / raw).resolve())
        parts = raw.parts
        if parts and parts[0] == "data" and len(parts) > 1:
            candidates.append((data_root / Path(*parts[1:])).resolve())
    return _dedupe(candidates)


def agent_image_dir() -> Path:
    return _configured_dir(settings.agent_image_dir)


def find_agent_avatar_path(agent_id: uuid.UUID) -> Path | None:
    image_dir = agent_image_dir() / str(agent_id)
    for suffix in _IMAGE_SUFFIXES:
        candidate = image_dir / f"avatar{suffix}"
        if candidate.is_file():
            return candidate
    if not image_dir.is_dir():
        return None
    for candidate in sorted(image_dir.glob("avatar.*")):
        if candidate.suffix.lower() in _IMAGE_SUFFIXES and candidate.is_file():
            return candidate
    return None


def is_render_name(name: str) -> bool:
    return _RENDER_NAME.fullmatch(name) is not None


def render_file_name() -> str:
    return f"render-{uuid.uuid4()}.png"


def builder_render_name(card_id: str, appearance: dict[str, str], capture_version: int) -> str:
    look = json.dumps([appearance, capture_version], sort_keys=True)
    return f"{card_id}-{hashlib.sha256(look.encode()).hexdigest()[:16]}"


def is_builder_render_of(name: str, appearance: dict[str, str], capture_version: int) -> bool:
    match = _BUILDER_RENDER_NAME.fullmatch(name)
    return match is not None and name == builder_render_name(match[1], appearance, capture_version)


def resolve_agent_image_path(
    stored_path: str | None,
    *,
    agent_id: uuid.UUID | None = None,
    image_source: str | None = None,
) -> Path | None:
    if stored_path:
        for candidate in _stored_path_candidates(stored_path):
            if candidate.is_file():
                return candidate
    if agent_id is None or image_source == IMAGE_SOURCE_3D:
        return None
    return find_agent_avatar_path(agent_id)


def build_agent_image_url(
    agent_id: uuid.UUID,
    *,
    updated_at: datetime,
    image_path: str | None,
    image_source: str | None = None,
) -> str | None:
    if resolve_agent_image_path(image_path, agent_id=agent_id, image_source=image_source) is None:
        return None
    stamp = (utc_timestamp(updated_at) - _EPOCH) // timedelta(microseconds=1)
    return f"/api/agents/{agent_id}/image?t={stamp}"


def visible_agent_image_url(agent: Agent) -> str | None:
    """Link the picture only where its GET route serves it (standard agents)."""
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD:
        return None
    return build_agent_image_url(
        agent.id,
        updated_at=agent.updated_at,
        image_path=agent.image_path,
        image_source=agent.image_source,
    )
