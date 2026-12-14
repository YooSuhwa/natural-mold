"""Run an attached PNG exporter without giving a browser access to host files."""

import asyncio
import base64
import io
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
        source, destination = [Path(a).relative_to(directory) for a in args[:2]]
        if (
            source.parent != Path(".moldy-work")
            or source.suffix.lower() != ".html"
            or not re.fullmatch(
                r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 _()-]{0,119}\.png", str(destination)
            )
        ):
            raise ValueError
        scale = float(args[2]) if len(args) == 3 else 2
        if not 1 <= scale <= 4:
            raise ValueError
        html = await asyncio.to_thread(_input, directory / source, 2 * 1024**2)
        script = await asyncio.to_thread(_input, skill / "scripts/export_png.py", 128 * 1024)
        data = await document_engine.run(
            "export",
            "html",
            "diagram",
            html,
            assets={"script": base64.b64encode(script).decode(), "scale": str(scale)},
        )
        await asyncio.to_thread(_store, data, directory / destination)
        return destination.name
    except FileExistsError:
        return "Error: 같은 이름의 파일이 있습니다. 다른 이름으로 저장하세요."
    except (ValueError, OSError, HTTPException, Image.DecompressionBombError, SyntaxError):
        return "Error: .moldy-work의 HTML, 새 PNG 파일명과 배율(1~4)을 확인하세요."
