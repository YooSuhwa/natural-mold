"""Install already downloaded offline snapshots, without any network fallback."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

ECOSYSTEMS = ("PyPI", "npm")


@lru_cache(maxsize=8)
def checksum(path: Path, stamp: tuple) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def version(path: Path) -> str:
    root = path.resolve(strict=True)
    raw = (root / "manifest.json").read_bytes()
    doc = json.loads(raw)
    if (
        not timedelta()
        <= datetime.now(UTC) - datetime.fromisoformat(doc["collected_at"])
        < timedelta(days=7)
    ):
        return "expired"
    for ecosystem in ECOSYSTEMS:
        archive = root / ecosystem / "all.zip"
        st = archive.stat()
        if (
            archive.resolve() != archive
            or checksum(archive, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
            != doc["archives"][ecosystem]["sha256"]
        ):
            return "missing"
    return hashlib.sha256(raw).hexdigest()


def activate(source: Path, directory: Path, collected_at: datetime, expected: dict[str, str]):
    directory.mkdir(parents=True, exist_ok=True)
    archives = {}
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp) / "bundle"
        for ecosystem in ECOSYSTEMS:
            relative = Path(ecosystem) / "all.zip"
            zpath = root / relative
            zpath.parent.mkdir(parents=True)
            shutil.copyfile(source / relative, zpath)
            actual = checksum(zpath, ())
            if actual != expected[ecosystem]:
                raise ValueError("snapshot checksum")
            found = False
            with zipfile.ZipFile(zpath) as archive:
                if archive.testzip() is not None:
                    raise ValueError("invalid archive")
                for entry in archive.infolist():
                    if entry.is_dir():
                        continue
                    item = json.loads(archive.read(entry))
                    if not item["id"]:
                        raise ValueError("missing id")
                    found |= any(
                        p.get("package", {}).get("ecosystem") == ecosystem
                        and bool(p["package"].get("name"))
                        for p in item.get("affected", [])
                    )
            if not found:
                raise ValueError("empty snapshot")
            archives[ecosystem] = {
                "source": f"https://osv-vulnerabilities.storage.googleapis.com/{relative}",
                "sha256": actual,
                "size": zpath.stat().st_size,
            }
        (root / "manifest.json").write_text(
            json.dumps({"collected_at": collected_at.isoformat(), "archives": archives})
        )
        identity = version(root)
        if identity in {"expired", "missing"}:
            raise ValueError(identity)
        active = directory / (identity + "-" + uuid4().hex)
        root.rename(active)
        link = directory / (".current-" + uuid4().hex)
        link.symlink_to(active.name)
        link.replace(directory / "current")
        return active


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("collected_at", type=datetime.fromisoformat)
    parser.add_argument("pypi")
    parser.add_argument("npm")
    args = parser.parse_args()
    activate(args.source, args.directory, args.collected_at, {"PyPI": args.pypi, "npm": args.npm})
