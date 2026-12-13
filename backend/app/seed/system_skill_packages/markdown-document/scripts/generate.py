"""Build a new Markdown file without exposing a partial result to the recorder."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

MAX_BYTES = 20 * 1024**2


def read_draft(root: Path, source: str) -> bytes:
    if source == "examples/notice.json":
        path = Path(__file__).resolve().parents[1] / source
    else:
        path = root / source
        if path.parent != root / ".moldy-work" or path.is_symlink() or not path.is_file():
            raise ValueError("작업 폴더의 초안을 선택해 주세요.")
    if path.stat().st_size > MAX_BYTES * 2:
        raise ValueError("초안이 너무 큽니다.")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    value = data.get("markdown") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.removeprefix("\ufeff").strip() or "\0" in value:
        raise ValueError("Markdown 본문을 입력해 주세요.")
    payload = value.encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ValueError("문서가 20 MiB를 넘습니다.")
    return payload


def publish(path: Path, data: bytes, work: Path, *, retry: bool) -> None:
    # A single link publishes the complete file, even when another invocation races.
    with tempfile.NamedTemporaryFile(dir=work) as draft:
        draft.write(data)
        draft.flush()
        os.fsync(draft.fileno())
        try:
            os.link(draft.name, path)
        except FileExistsError:
            if (
                not retry
                or path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != len(data)
                or path.read_bytes() != data
            ):
                raise ValueError("같은 이름의 파일이 있습니다. 다른 이름을 정해 주세요.") from None


def generate(source: str, name: str) -> None:
    if (
        Path(name).name != name
        or Path(name).suffix.lower() != ".md"
        or len(name) > 120
        or len(name.encode()) > 255
        or name.startswith(".")
        or "\\" in name
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError("경로 없이 .md 파일 이름을 입력해 주세요.")
    root = Path(os.environ["OUTPUTS_DIR"]).resolve()
    work = root / ".moldy-work"
    if work.is_symlink():
        raise ValueError("작업 폴더를 확인해 주세요.")
    work.mkdir(exist_ok=True)
    output = root / name
    data = read_draft(root, source)
    digest = hashlib.sha256(data).hexdigest()
    run = os.getenv("MOLDY_DOCUMENT_RUN")
    retry = False
    if run:
        key = hashlib.sha256(f"{run}\0{name}".encode()).hexdigest()
        intent = work / f"publish-{key}"
        retry = intent.is_file() and not intent.is_symlink()
        if not retry and output.exists():
            raise ValueError("이미 있는 문서는 편집 요청으로 변경해 주세요.")
        publish(intent, digest.encode(), work, retry=True)
    publish(output, data, work, retry=retry)
    print(json.dumps({"file": name, "sha256": digest, "ok": True}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    generate(args.input, args.output)
