"""Run an attached PNG exporter without giving a browser access to host files."""

import asyncio
import base64
import io
import json
import re
from pathlib import Path

from fastapi import HTTPException
from PIL import Image

from app.services.artifacts import document_engine


def _input(path: Path, limit: int) -> bytes:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError
    return data


def _store(data: bytes, output: Path) -> None:
    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        if image.width * image.height > 20_000_000:
            raise ValueError
        image.verify()
    with output.open("xb") as stream:
        stream.write(data)


async def export_png(skill: Path, directory: Path, args: list[str]) -> str:
    if not document_engine.enabled("diagram"):
        return "Error: 도식 PNG 내보내기용 격리 실행 환경이 필요합니다."
    try:
        if len(args) not in (2, 3):
            raise ValueError
        draft = args[0].startswith("draft-")
        destination = Path(args[1]).relative_to(directory)
        source = Path(args[0]).relative_to(directory) if not draft else None
        if (
            source is not None
            and (source.parent != Path(".moldy-work") or source.suffix.lower() != ".html")
            or not re.fullmatch(
                r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 _()-]{0,119}\.png", str(destination)
            )
        ):
            raise ValueError
        scale = float(args[2]) if len(args) == 3 else 2
        if not 1 <= scale <= 4:
            raise ValueError
        if (directory / destination).exists():
            raise FileExistsError
        scripts = {"script": "export_png.py"}
        if source is None:
            from app.services.document_studio.chat_draft import diagram_source

            html = diagram_source(args[0], destination.stem)
            scripts.update(check="self_check.py", geometry="verify-geometry.py")
        else:
            html = await asyncio.to_thread(_input, directory / source, 2 * 1024**2)
        assets = {"scale": str(scale)}
        for key, filename in scripts.items():
            content = await asyncio.to_thread(_input, skill / "scripts" / filename, 128 * 1024)
            assets[key] = base64.b64encode(content).decode()
        data = await document_engine.run(
            "check_export" if draft else "export", "html", "diagram", html, assets=assets
        )
        if draft and data.startswith(b"{"):
            findings = json.loads(data).get("findings")
            if isinstance(findings, str):
                return "Error: PNG 저장 전에 도식 초안을 수정하세요.\n" + findings[:1800]
            raise ValueError
        from app.skills.execution.skill_dispatch import recheck

        await recheck()
        await asyncio.to_thread(_store, data, directory / destination)
        return destination.name
    except FileExistsError:
        return "Error: 같은 이름의 파일이 있습니다. 다른 이름으로 저장하세요."
    except (ValueError, OSError, HTTPException, Image.DecompressionBombError, SyntaxError):
        return "Error: 도식 초안 또는 작업 폴더의 HTML, 새 PNG 파일명과 배율(1~4)을 확인하세요."
