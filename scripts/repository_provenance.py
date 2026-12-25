"""Git provenance of a coverage run: which commits it measured, from a clean checkout."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_GIT: Final = "/usr/bin/git"
_COMMIT_ID: Final = re.compile(r"^[0-9a-f]{40,64}$")


class ProvenanceError(RuntimeError):
    """Return stable, secret-free failure identifiers at the command boundary."""


@dataclass(frozen=True, slots=True)
class RepositoryProvenance:
    base_sha: str
    head_sha: str


def _git(repo_root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the system Git with a fixed, secret-free environment."""
    try:
        return subprocess.run(
            [_GIT, *arguments],
            cwd=repo_root,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise ProvenanceError("trusted_tool_start_failed") from error


def resolve_provenance(base: str, repo_root: Path) -> RepositoryProvenance:
    """Resolve full commit identities and require a clean tracked/untracked worktree."""
    base_result = _git(repo_root, "rev-parse", "--verify", f"{base}^{{commit}}")
    head_result = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    base_sha = base_result.stdout.strip()
    head_sha = head_result.stdout.strip()
    if (
        base_result.returncode != 0
        or head_result.returncode != 0
        or not _COMMIT_ID.fullmatch(base_sha)
        or not _COMMIT_ID.fullmatch(head_sha)
    ):
        raise ProvenanceError("base_not_commit")
    if _git(repo_root, "merge-base", "--is-ancestor", base_sha, head_sha).returncode != 0:
        raise ProvenanceError("base_not_ancestor")
    provenance = RepositoryProvenance(base_sha, head_sha)
    verify_provenance(provenance, repo_root)
    return provenance


def verify_provenance(expected: RepositoryProvenance, repo_root: Path) -> None:
    """Fail when HEAD or any non-ignored worktree entry changed since it was resolved."""
    head = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    status = _git(repo_root, "status", "--porcelain=v1", "--untracked-files=all")
    if (
        head.returncode != 0
        or head.stdout.strip() != expected.head_sha
        or status.returncode != 0
        or bool(status.stdout)
    ):
        raise ProvenanceError("repository_changed")
