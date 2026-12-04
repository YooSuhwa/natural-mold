"""Disk files mounted into a single room execution binding."""

import os
from pathlib import Path

from deepagents.backends.protocol import DeleteResult, EditResult

from app.agent_runtime.room_result_files import RoomResultFiles
from app.agent_runtime.runtime_filesystem_secure_backend import SecureRuntimeFilesystemBackend
from app.agent_runtime.runtime_filesystem_secure_fd import (
    open_private_regular,
    open_verified_directory,
)
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.room_files import MAX_ROOM_FILE_BYTES


class RoomFilesystemBackend(SecureRuntimeFilesystemBackend):
    """Constrain SDK bulk I/O and directory walks as well as the model-facing tools."""

    def __init__(
        self,
        data_dir: Path,
        context: RoomExecutionContext,
        memo_agent_id: str | None,
        *,
        legacy_reads: bool = False,
    ) -> None:
        super().__init__(root_dir=data_dir, virtual_mode=True)
        self._outputs = ("conversations", str(context.conversation_id))
        self.results = RoomResultFiles(context, self._legacy_content if legacy_reads else None)
        self._skills = ("runtime", str(context.conversation_id))
        self._memo = ("agents", memo_agent_id, "AGENTS.md") if memo_agent_id else None

    def _legacy_content(self, filename: str) -> bytes | None:
        # Only an existing, regular file beneath the original worker's exact binding can be read.
        parent = open_verified_directory(self.cwd, self._outputs, create=False)
        if parent is None:
            return None
        try:
            opened = open_private_regular(parent, filename)
            if opened is None:
                return None
            with os.fdopen(opened[0], "rb") as stream:
                return stream.read(MAX_ROOM_FILE_BYTES + 1)
        finally:
            os.close(parent)

    def _validated_parts(self, file_path: str) -> tuple[str, ...]:
        parts = super()._validated_parts(file_path)
        if parts[:2] != self._skills and parts != self._memo:
            raise PermissionError("file belongs to another execution scope")
        return parts

    def _directory_parts(self, path: str) -> tuple[str, ...]:
        return self._validated_parts(path)

    def _write_bytes(self, file_path: str, content: bytes) -> None:
        raise PermissionError("room runtime inputs are read-only")

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        return EditResult(error="filesystem access denied")

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error="filesystem access denied")
