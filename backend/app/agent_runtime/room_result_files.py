"""Deep Agents result files backed by the current assignment's private versions."""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from deepagents.backends.protocol import (
    PERMISSION_DENIED,
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import perform_string_replacement, slice_read_response

from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.room_files import room_file_media_type
from app.conversation_gate.room_run_files import read_room_run_file, write_room_run_file
from app.exceptions import AppError


class RoomResultFiles(BackendProtocol):
    def __init__(
        self,
        context: RoomExecutionContext,
        legacy_content: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self.context = context
        self.prefix = f"/conversations/{context.conversation_id}/"
        self._legacy_content = legacy_content

    @staticmethod
    def _name(path: str) -> str:
        if not path.startswith("/"):
            raise ValueError("Expected an absolute mounted path")
        name = path[1:]
        room_file_media_type(name)
        return name

    async def _load(self, path: str) -> bytes | None:
        return await read_room_run_file(
            self.context, self._name(path), legacy_content=self._legacy_content
        )

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        try:
            safe = await write_room_run_file(self.context, self._name(file_path), content)
        except (AppError, ValueError, OSError):
            return WriteResult(error=PERMISSION_DENIED)
        return WriteResult(path="/" + safe)

    async def aedit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        try:
            prior = await self._load(file_path)
            if prior is None:
                return EditResult(error=PERMISSION_DENIED)
            replacement = perform_string_replacement(
                prior.decode(), old_string, new_string, replace_all
            )
            if isinstance(replacement, str):
                return EditResult(error="replacement did not match")
            text, count = replacement
            safe = await write_room_run_file(
                self.context,
                self._name(file_path),
                text,
                previous=hashlib.sha256(prior).hexdigest(),
            )
        except (AppError, ValueError, OSError):
            return EditResult(error=PERMISSION_DENIED)
        return EditResult(path="/" + safe, occurrences=count)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        try:
            raw = await self._load(file_path)
            if raw is not None:
                return slice_read_response(
                    {"content": raw.decode(), "encoding": "utf-8"}, offset, limit
                )
        except (AppError, ValueError, OSError):
            pass
        return ReadResult(error=PERMISSION_DENIED)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        results = []
        for path in paths:
            try:
                content = await self._load(path)
            except (AppError, ValueError, OSError):
                content = None
            results.append(
                FileDownloadResponse(
                    path=path,
                    content=content,
                    error=None if content is not None else PERMISSION_DENIED,
                )
            )
        return results

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(error=PERMISSION_DENIED)

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(error=PERMISSION_DENIED)

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        return EditResult(error=PERMISSION_DENIED)

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error=PERMISSION_DENIED)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return [FileDownloadResponse(path=path, error=PERMISSION_DENIED) for path in paths]

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=path, error=PERMISSION_DENIED) for path, _ in files]

    def ls(self, path: str) -> LsResult:
        return LsResult(error=PERMISSION_DENIED)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(error=PERMISSION_DENIED)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> GrepResult:
        return GrepResult(error=PERMISSION_DENIED)
