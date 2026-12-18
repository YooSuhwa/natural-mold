from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

EXCLUDED_FILE_NAMES: Final[frozenset[str]] = frozenset({".DS_Store"})
EXCLUDED_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {".moldy-output", ".moldy-runtime", "__moldy_outputs__", "__moldy_runtime__"}
)
EXCLUDED_FILE_SUFFIXES: Final[tuple[str, ...]] = ("~", ".swp", ".swo")


@dataclass(frozen=True, slots=True)
class PackageHashError(Exception):
    path: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}: {self.reason}"


def compute_package_tree_hash(root: Path) -> str:
    if root.is_symlink():
        raise PackageHashError(".", "symlink not allowed")
    root_path = root.resolve()
    if not root_path.is_dir():
        raise PackageHashError(path=root.as_posix(), reason="not a directory")

    return digest_package_files(manifest(root_path))


def canonical_path(name: str) -> str:
    if (
        not name
        or any(part in ("", ".", "..") for part in name.split("/"))
        or any(ch in "\\:" or ord(ch) < 32 for ch in name)
    ):
        raise PackageHashError(name, "invalid relative path")
    return unicodedata.normalize("NFC", name)


def register_path(seen: dict[str, str], name: str) -> str:
    rel = canonical_path(name)
    for path in (*reversed(Path(rel).parents), Path(rel)):
        key = path.as_posix().casefold()
        if key in seen and (path.as_posix() != seen[key] or path.as_posix() == rel):
            raise PackageHashError(rel, "duplicate or ambiguous package path")
        seen[key] = path.as_posix()
    return rel


def manifest(root: Path, limit: int | None = None) -> Iterable[tuple[str, bytes]]:
    if root.is_symlink() or not root.is_dir():
        raise PackageHashError(".", "invalid root")
    seen: dict[str, str] = {}
    entries = sorted(
        (register_path(seen, p.relative_to(root).as_posix()), p) for p in _iter_hashable_files(root)
    )
    total = 0
    for rel, path in entries:
        if limit is not None and total + path.stat().st_size > limit:
            raise PackageHashError(rel, "too large")
        data = path.read_bytes()
        total += len(data)
        if limit is not None and total > limit:
            raise PackageHashError(rel, "too large")
        yield rel, data


def digest_package_files(files: Iterable[tuple[str, bytes]]) -> str:
    """Hash an ordered manifest of actual bytes, including path and length."""
    hasher = hashlib.sha256()
    for rel, data in files:
        file_digest = hashlib.sha256(data).hexdigest()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(file_digest.encode("ascii"))
        hasher.update(b"\0")
    return hasher.hexdigest()


def _iter_hashable_files(root_path: Path) -> list[Path]:
    entries = sorted(root_path.rglob("*"), key=lambda path: path.relative_to(root_path).as_posix())
    files: list[Path] = []
    for entry in entries:
        rel = entry.relative_to(root_path)
        if entry.is_symlink():
            raise PackageHashError(path=rel.as_posix(), reason="symlink not allowed")
        if not entry.is_dir() and (not entry.is_file() or entry.stat().st_nlink != 1):
            raise PackageHashError(rel.as_posix(), "unsupported file")
        if entry.is_file() and not _is_excluded(rel):
            files.append(entry)
    return files


def _is_excluded(rel: Path) -> bool:
    name = rel.name
    return (
        name in EXCLUDED_FILE_NAMES
        or name.endswith(EXCLUDED_FILE_SUFFIXES)
        or any(part in EXCLUDED_DIR_NAMES for part in rel.parts)
    )


def is_excluded_package_path(rel: str | Path) -> bool:
    return _is_excluded(Path(rel))
