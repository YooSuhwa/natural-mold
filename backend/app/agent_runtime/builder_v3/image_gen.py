from __future__ import annotations

import json
from pathlib import Path

from app.services.agent_image_paths import agent_image_dir


def _builder_image_dir(session_id: str) -> Path:
    base = agent_image_dir() / "_builder" / session_id
    base.mkdir(parents=True, exist_ok=True)
    return base


def builder_upload_record(session_id: str, name: str) -> dict[str, object] | None:
    path = agent_image_dir() / "_builder" / session_id / f"{name}.json"
    image = path.with_suffix(".png")
    try:
        if not image.is_file():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def public_url_for(session_id: str, filename: str) -> str:
    """프론트가 fetch할 수 있는 공개 URL."""
    return f"/api/builder/{session_id}/image/{filename}"


def resolve_local_path(session_id: str, filename: str) -> Path | None:
    """공개 URL의 filename으로 디스크 경로를 찾는다 (라우터에서 서빙용)."""
    safe = Path(filename).name
    candidate = _builder_image_dir(session_id) / safe
    if candidate.exists() and candidate.is_file():
        return candidate
    return None
