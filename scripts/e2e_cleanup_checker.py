"""Stable public facade for independent isolated-E2E receipt validation."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from e2e_cleanup_contract import require
from e2e_cleanup_export import (
    SECRET_VALUES,
    SENSITIVE_WORDS,
    TEST_NAME_FIELDS,
    validate_export,
)
from e2e_cleanup_lifecycle import validate_lifecycle, validate_live_absence
from e2e_cleanup_outcome import validate_cleanup, validate_egress, validate_outcome
from e2e_failure_diagnostics import (
    FailureDiagnosticError,
    parse_failure_diagnostics,
    validated_failure_count,
)
from postgres_cleanup_checker import (
    ManifestValidationError,
    load_manifest,
    refuse_manifest_secrets,
)

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
type ArtifactScope = Literal["manifest-only", "full"]
_EMPTY_PREEXECUTION_EXPORT: Final = {
    "schema_version": 1,
    "secret_scan_passed": False,
    "failure_code": None,
    "export_directory": None,
    "manifest": None,
    "files": [],
    "screenshots": [],
    "source_rejection": None,
}
_PREEXECUTION_TOP_KEYS: Final = frozenset(
    {
        "schema_version",
        "runner",
        "lane",
        "project",
        "workers",
        "retries",
        "reuse_existing_server",
        "status",
        "failure_reason",
        "child_exit_code",
        "self_test",
        "run_id",
        "owned_run_root",
        "owned_database",
        "owned_backend",
        "owned_frontend",
        "owned_proxy",
        "postgres_image",
        "server_version_num",
        "alembic_head",
        "alembic_current",
        "schema_fingerprint",
        "second_upgrade_idempotent",
        "frontend_port",
        "backend_port",
        "selected_ids",
        "executed_ids",
        "unexpected_failures",
        "export",
        "egress",
        "cleanup",
    }
)


def _empty_preexecution_export(export: object) -> bool:
    """Recognize the only exporter-free receipt accepted before a scripted selection."""
    return isinstance(export, dict) and export == _EMPTY_PREEXECUTION_EXPORT


def validate_payload(
    payload: dict[str, object],
    *,
    repository_root: Path = REPO_ROOT,
    receipt_path: Path | None = None,
) -> ArtifactScope:
    """Validate logical E2E facts and their persistent redacted export."""
    refuse_manifest_secrets(
        payload,
        receipt_path.name if receipt_path else "manifest",
        SECRET_VALUES,
        SENSITIVE_WORDS,
        TEST_NAME_FIELDS,
    )
    require(
        payload.get("schema_version") == 1 and payload.get("runner") == "moldy-isolated-e2e",
        "runner",
    )
    lane, project, database_owned = validate_lifecycle(payload)
    export_value = payload.get("export")
    diagnostic_export = _empty_preexecution_export(export_value)
    rejection = (
        None if diagnostic_export else validate_export(export_value, project, repository_root)
    )
    export = export_value if isinstance(export_value, dict) else {}
    top_current_keys = {
        "attempt_id",
        "export_directory_absolute",
        "export_tree_sha256",
        "screenshots",
    }
    nested_current_keys = {
        "attempt_id",
        "export_directory_absolute",
        "export_tree_sha256",
        "screenshots_absolute",
    }
    present_top = set(payload) & top_current_keys
    present_nested = set(export) & nested_current_keys
    require(
        (present_top == set() and present_nested == set())
        or (present_top == top_current_keys and present_nested == nested_current_keys),
        "export_schema_variant",
    )
    if present_nested:
        require(payload.get("attempt_id") == export.get("attempt_id"), "attempt_id")
        require(
            payload.get("export_directory_absolute") == export.get("export_directory_absolute"),
            "export_directory_absolute",
        )
        require(
            payload.get("export_tree_sha256") == export.get("export_tree_sha256"),
            "export_tree",
        )
        require(
            payload.get("screenshots") == export.get("screenshots_absolute"),
            "screenshots",
        )
    diagnostics_value = payload.get("unexpected_failures")
    if "unexpected_failures" not in payload and (
        payload.get("status") == "passed" or payload.get("self_test") != "normal"
    ):
        diagnostics_value = []
    try:
        diagnostics = parse_failure_diagnostics(diagnostics_value, project)
        validated_failure_count(payload, len(diagnostics))
    except FailureDiagnosticError as error:
        raise ManifestValidationError("failure_diagnostics") from error
    if rejection is not None:
        require(
            tuple((item.node_id, item.status) for item in rejection.tests)
            == tuple((item.node_id, item.status) for item in diagnostics),
            "source_rejection",
        )
    outcome = validate_outcome(payload, lane, project, source_rejected=rejection is not None)
    diagnostic_preexecution = outcome == "preexecution"
    selection_failure = outcome == "selection-failure"
    execution_startup_failure = outcome == "execution-startup-failure"
    require(diagnostic_preexecution is diagnostic_export, "preexecution_export")
    if diagnostic_preexecution:
        require(set(payload) == _PREEXECUTION_TOP_KEYS, "preexecution_schema")
    if selection_failure or execution_startup_failure:
        expected_keys = _PREEXECUTION_TOP_KEYS | present_top
        require(set(payload) - {"portless_port"} == expected_keys, "selection_failure_schema")
        files = export.get("files")
        if not isinstance(files, list):
            raise ManifestValidationError("selection_artifacts")
        exported_paths = {item.get("path") for item in files if isinstance(item, dict)}
        required_paths = {"results/selection.json", "results/selection.log"}
        if execution_startup_failure:
            required_paths.update({"results/execution.log", "results/execution.stderr.log"})
        require(required_paths.issubset(exported_paths), "selection_artifacts")
    if (
        diagnostic_preexecution
        or selection_failure
        or execution_startup_failure
        or payload.get("status") == "passed"
    ):
        require(not diagnostics and rejection is None, "failure_diagnostics")
    elif payload.get("self_test") == "normal":
        if payload.get("failure_reason") == "artifact_export_failed":
            require(not diagnostics and rejection is not None, "failure_diagnostics")
        else:
            require(bool(diagnostics), "failure_diagnostics")
    else:
        require(rejection is None, "source_rejection")
    executed = payload.get("executed_ids")
    require(
        isinstance(executed, list) and all(item.node_id in executed for item in diagnostics),
        "failure_diagnostics",
    )
    validate_egress(payload.get("egress"), lane)
    validate_cleanup(
        payload,
        database_owned,
        diagnostic_preexecution=diagnostic_preexecution,
    )
    return "manifest-only" if diagnostic_preexecution else "full"


def load_and_validate(path: Path, *, repository_root: Path = REPO_ROOT) -> None:
    """Read through the shared no-follow boundary before independent E2E validation."""
    payload = load_manifest(path)
    validate_payload(payload, repository_root=repository_root, receipt_path=path)
    validate_live_absence(payload)


__all__ = [
    "ManifestValidationError",
    "load_and_validate",
    "validate_live_absence",
    "validate_payload",
]
