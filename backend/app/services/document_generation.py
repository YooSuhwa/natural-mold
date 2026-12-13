"""Recover a managed Markdown publish independently of output directory deltas."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

from app.models.document_generation_output import DocumentGenerationOutput
from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifacts.snapshots import ArtifactFileState, ArtifactSnapshot


def _marker(path: Path, run_id: str) -> Path:
    key = hashlib.sha256(f"{run_id}\0{path.name}".encode()).hexdigest()
    return path.parent / ".moldy-work" / f"publish-{key}"


def _managed(state: ArtifactFileState, run_id: str) -> bool:
    if state.normalized.extension != "md" or state.normalized.logical_path != state.path.name:
        return False
    marker = _marker(state.path, run_id)
    return not marker.parent.is_symlink() and not marker.is_symlink() and marker.is_file()


def recover_pending(snapshot: ArtifactSnapshot, run_id: str) -> ArtifactSnapshot:
    # A worker can stop after the atomic link and before the DB transaction.
    # Re-offer only receipts from this run. Existing v1 rows are deduplicated on ingest.
    return ArtifactSnapshot(
        files={name: state for name, state in snapshot.files.items() if not _managed(state, run_id)}
    )


def validate_document_output(state: ArtifactFileState, run_id: str, digest: str) -> bool:
    if not _managed(state, run_id):
        return False
    marker = _marker(state.path, run_id)
    if marker.stat().st_size != 64 or marker.read_bytes() != digest.encode("ascii"):
        raise ValueError("Generated document does not match its publication digest")
    if not 0 < state.size_bytes <= MAX_EDIT_BYTES:
        raise ValueError("Invalid document size")
    with state.path.open("rb") as stream:
        data = stream.read(MAX_EDIT_BYTES + 1)
    if (
        len(data) != state.size_bytes
        or hashlib.sha256(data).hexdigest() != digest
        or not data.decode("utf-8-sig").strip()
        or b"\0" in data
    ):
        raise ValueError("Invalid Markdown output")
    return True


def generation_receipt(
    artifact_id: UUID, version_id: UUID, conversation_id: UUID, run_id: str, name: str, digest: str
) -> DocumentGenerationOutput:
    # Include the owner conversation even for old clients with non-UUID message ids.
    key = hashlib.sha256(f"{conversation_id}\0{name}".encode()).hexdigest()
    return DocumentGenerationOutput(
        artifact_id=artifact_id,
        version_id=version_id,
        run_id=run_id,
        output_id=key,
        request_hash=hashlib.sha256(f"md-v1\0{key}\0{digest}".encode()).hexdigest(),
        checked_sha256=digest,
        generator_build="markdown-document/1.0.0",
        spec_revision=1,
        validation={"utf8": True, "nonempty": True, "sha256": True},
    )
