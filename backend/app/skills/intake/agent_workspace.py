from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from uuid import UUID

from app.agent_runtime.offload_storage_fd import nofollow_flags
from app.agent_runtime.runtime_filesystem_secure_fd import (
    open_private_regular,
    open_verified_child_directory,
    open_verified_directory,
)
from app.agent_runtime.sandbox_contract import MAX_OUTPUT_FILE_BYTES, valid_output_name
from app.agent_runtime.skill_sandbox import MAX_OUTPUT_TOTAL_BYTES
from app.config import settings
from app.exceptions import AppError
from app.skills.package_hash import PackageHashError, canonical_path, register_path

from . import agent_file_tools

type Entries = tuple[tuple[str, bytes], ...]
type Tree = dict[str, bytes | Tree]

MAX_FILES = 16
MAX_DEPTH = 3


def _sandbox_error() -> AppError:
    return AppError("sandbox_error", "실행 결과 파일을 확인할 수 없어요.", 409)


def output_limit() -> int:
    return min(1024**2, MAX_OUTPUT_FILE_BYTES, settings.artifact_max_bytes)


def _outputs(outputs: dict[str, bytes]) -> Entries:
    seen: dict[str, str] = {}
    total = 0
    if not isinstance(outputs, dict) or len(outputs) > MAX_FILES:
        raise ValueError
    for name, data in outputs.items():
        if (
            not isinstance(name, str)
            or not isinstance(data, bytes)
            or len(data) > output_limit()
            or register_path(seen, name) != name
            or name.count("/") > MAX_DEPTH
            or not all(valid_output_name(part) for part in name.split("/"))
            or any(parent.as_posix() in outputs for parent in PurePosixPath(name).parents)
        ):
            raise ValueError
        total += len(data)
        if total > min(4 * 1024**2, MAX_OUTPUT_TOTAL_BYTES):
            raise ValueError
    return tuple(sorted(outputs.items()))


def _tree(entries: Entries) -> Tree:
    result: Tree = {}
    for name, data in entries:
        if canonical_path(name) != name:
            raise ValueError
        directory = result
        *parts, leaf = name.split("/")
        for part in parts:
            child = directory.setdefault(part, {})
            if not isinstance(child, dict):
                raise ValueError
            directory = child
        if leaf in directory:
            raise ValueError
        directory[leaf] = data
    return result


@contextmanager
def _child(parent: int, name: str, *, new: bool = False) -> Iterator[int]:
    if new:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    fd, _ = open_verified_child_directory(parent, name)
    try:
        yield fd
    finally:
        os.close(fd)


def _write(fd: int, tree: Tree) -> None:
    for name, value in tree.items():
        if isinstance(value, dict):
            with _child(fd, name, new=True) as child:
                _write(child, value)
        else:
            mode = nofollow_flags(os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(os.open(name, mode, 0o400, dir_fd=fd), "wb") as stream:
                stream.write(value)


def _compare(fd: int, expected: Tree) -> None:
    with os.scandir(fd) as children:
        names = [canonical_path(item.name) for item in children]
    if len(names) != len(expected) or set(names) != expected.keys():
        raise ValueError
    for name, value in expected.items():
        if isinstance(value, dict):
            with _child(fd, name) as child:
                _compare(child, value)
        else:
            inspected = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(inspected.st_mode) or inspected.st_nlink != 1:
                raise ValueError
            opened = open_private_regular(fd, name, inspected)
            if opened is None:
                raise ValueError
            file_fd, metadata = opened
            with os.fdopen(file_fd, "rb") as stream:
                if metadata.st_size != len(value) or stream.read(len(value) + 1) != value:
                    raise ValueError


@contextmanager
def _runs(run_id: UUID, trial_id: UUID, *, create: bool = False) -> Iterator[int | None]:
    if not isinstance(run_id, UUID) or not isinstance(trial_id, UUID):
        raise ValueError
    fd = open_verified_directory(
        Path(settings.data_root).resolve(), ("skill-evaluation-runs",), create=create
    )
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def cleanup_workspace(run_id: UUID, trial_id: UUID) -> None:
    try:
        with _runs(run_id, trial_id) as parent:
            if parent is None:
                return
            with _child(parent, str(run_id)) as run:
                with suppress(FileNotFoundError):
                    shutil.rmtree(str(trial_id), dir_fd=run)
                with os.scandir(run) as children:
                    if any(item.name == str(trial_id) for item in children):
                        raise ValueError
            try:
                os.rmdir(str(run_id), dir_fd=parent)
            except OSError as exc:
                if exc.errno != errno.ENOTEMPTY:
                    raise
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        raise _sandbox_error() from None


@dataclass(slots=True, kw_only=True)
class TrialWorkspace:
    run_id: UUID
    trial_id: UUID
    slug: str
    scripts: tuple[str, ...]
    _skill: Entries = field(repr=False)
    _inputs: Entries = field(repr=False)
    _outputs: Entries = field(repr=False, default=())
    _closed: bool = False

    @classmethod
    def open(
        cls,
        *,
        run_id: UUID,
        trial_id: UUID,
        slug: str,
        scripts: tuple[str, ...],
        skill: Entries,
        inputs: Entries,
    ) -> TrialWorkspace:
        workspace = cls(
            run_id=run_id,
            trial_id=trial_id,
            slug=slug,
            scripts=scripts,
            _skill=skill,
            _inputs=inputs,
        )
        created = False
        try:
            with _runs(run_id, trial_id, create=True) as parent:
                if parent is None or canonical_path(slug) != slug or "/" in slug:
                    raise ValueError
                with suppress(FileExistsError):
                    os.mkdir(str(run_id), mode=0o700, dir_fd=parent)
                with _child(parent, str(run_id)) as run:
                    os.mkdir(str(trial_id), mode=0o700, dir_fd=run)
                    created = True
                    with _child(run, str(trial_id)) as trial:
                        _write(trial, workspace._tree())
            workspace.verify()
            return workspace
        except (AppError, OSError, ValueError, PackageHashError, RecursionError) as exc:
            if created:
                cleanup_workspace(run_id, trial_id)
            if isinstance(exc, AppError):
                raise
            raise _sandbox_error() from None

    @property
    def has_skill(self) -> bool:
        return bool(self._skill)

    @property
    def skill(self) -> dict[str, bytes]:
        return dict(self._skill)

    @property
    def inputs(self) -> dict[str, bytes]:
        return dict(self._inputs)

    @property
    def outputs(self) -> dict[str, bytes]:
        return dict(self._outputs)

    def _tree(self) -> Tree:
        tree: Tree = {"inputs": _tree(self._inputs), "outputs": _tree(self._outputs)}
        if self.has_skill:
            tree["skills"] = {self.slug: _tree(self._skill)}
        return tree

    @contextmanager
    def _trial(self) -> Iterator[int]:
        with _runs(self.run_id, self.trial_id) as parent:
            if parent is None or self._closed:
                raise ValueError
            with _child(parent, str(self.run_id)) as run, _child(run, str(self.trial_id)) as trial:
                yield trial

    def verify(self) -> None:
        try:
            with self._trial() as trial:
                _compare(trial, self._tree())
        except (OSError, ValueError, PackageHashError, RecursionError):
            raise AppError("evaluation_changed", "평가에 쓰는 파일이 변경됐어요.", 409) from None

    def files(self) -> list[dict]:
        self.verify()
        return [
            {"name": name, "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            for name, body in self._outputs
        ]

    def replace_outputs(self, outputs: dict[str, bytes]) -> None:
        self.verify()
        try:
            entries = _outputs(outputs)
            with self._trial() as trial:
                with _child(trial, "next", new=True) as stage:
                    _write(stage, _tree(entries))
                    _compare(stage, _tree(entries))
                shutil.rmtree("outputs", dir_fd=trial)
                os.rename("next", "outputs", src_dir_fd=trial, dst_dir_fd=trial)
            self._outputs = entries
        except (OSError, ValueError, PackageHashError):
            raise _sandbox_error() from None

    def tools(self) -> list[dict]:
        return agent_file_tools.schemas()

    def validate(self, name: str, args: dict) -> None:
        agent_file_tools.validate(self, name, args)

    def invoke(self, name: str, args: dict) -> tuple[str, dict]:
        self.verify()
        return agent_file_tools.invoke(self, name, args)

    def close(self) -> None:
        if not self._closed:
            cleanup_workspace(self.run_id, self.trial_id)
            self._closed = True
            self._skill = self._inputs = self._outputs = ()
