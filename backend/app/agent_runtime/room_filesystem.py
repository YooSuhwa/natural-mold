"""Disk files mounted into a single room execution binding."""

from pathlib import Path

from deepagents.backends.protocol import DeleteResult, EditResult

from app.agent_runtime.runtime_filesystem_secure_backend import SecureRuntimeFilesystemBackend


class RoomFilesystemBackend(SecureRuntimeFilesystemBackend):
    """Constrain SDK bulk I/O and directory walks as well as the model-facing tools."""

    def __init__(self, data_dir: Path, thread_id: str, memo_agent_id: str | None) -> None:
        super().__init__(root_dir=data_dir, virtual_mode=True)
        self._outputs = ("conversations", thread_id)
        self._skills = ("runtime", thread_id)
        self._memo = ("agents", memo_agent_id, "AGENTS.md") if memo_agent_id else None

    def _validated_parts(self, file_path: str) -> tuple[str, ...]:
        parts = super()._validated_parts(file_path)
        if parts[:2] not in (self._outputs, self._skills) and parts != self._memo:
            raise PermissionError("file belongs to another execution scope")
        return parts

    def _directory_parts(self, path: str) -> tuple[str, ...]:
        return self._validated_parts(path)

    def _writable(self, path: str) -> bool:
        parts = self._validated_parts(path)
        return parts[:2] == self._outputs and ".previews" not in (p.casefold() for p in parts)

    def _write_bytes(self, file_path: str, content: bytes) -> None:
        if not self._writable(file_path):
            raise PermissionError("room runtime inputs are read-only")
        super()._write_bytes(file_path, content)

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> EditResult:
        try:
            if self._writable(file_path):
                return super().edit(file_path, old_string, new_string, replace_all)
        except (OSError, ValueError):
            pass
        return EditResult(error="filesystem access denied")

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error="filesystem access denied")
