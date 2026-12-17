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


def _validate_archive(path: Path, ecosystem: str) -> None:
    # Match the offline reader's limits before expanding any member.
    if path.stat().st_size > 512 * 1024**2:
        raise ValueError("oversized archive")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > 500_000 or sum(m.file_size for m in members) > 768 * 1024**2:
            raise ValueError("oversized snapshot")
        found = False
        for entry in members:
            if entry.is_dir():
                continue
            if entry.file_size > 2 * 1024**2:
                raise ValueError("oversized advisory")
            # Reading each whole member also verifies its CRC.
            item = json.loads(archive.read(entry))
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise ValueError("invalid advisory id")
            if not isinstance(item.get("affected"), list):
                raise ValueError("invalid affected entries")
            if "withdrawn" in item:
                stamp = item["withdrawn"]
                if not isinstance(stamp, str) or not stamp.endswith("Z"):
                    raise ValueError("invalid withdrawal")
                datetime.fromisoformat(stamp)
            for entry_data in item["affected"]:
                if not isinstance(entry_data, dict):
                    raise ValueError("invalid affected entry")
                package = entry_data.get("package")
                if package is None:
                    continue
                if not isinstance(package, dict) or not isinstance(package.get("ecosystem"), str):
                    raise ValueError("invalid package")
                if package["ecosystem"] == ecosystem:
                    name = package.get("name")
                    if not isinstance(name, str) or not 1 <= len(name) <= 256:
                        raise ValueError("invalid package name")
                    found |= "withdrawn" not in item
        if not found:
            raise ValueError("empty snapshot")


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
            _validate_archive(zpath, ecosystem)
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
