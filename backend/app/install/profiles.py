"""Install profiles: which components an installation is expected to run (plan §11, D49).

A profile only sets expectations for the operator's system status; it switches nothing on
or off. CPU, GPU, RAM and storage budgets per profile are decided after measurement (D49).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

ProfileKey = Literal["minimal", "external_api", "gpu", "kubernetes", "airgapped"]
ComponentKey = Literal[
    "database",
    "pgvector",
    "worker",
    "object_store",
    "mcp_runtime",
    "pii_detector",
    "skill_sandbox",
    "opensearch",
]
Requirement = Literal["required", "recommended", "optional"]

COMPONENTS: Final[tuple[ComponentKey, ...]] = (
    "database",
    "pgvector",
    "worker",
    "object_store",
    "mcp_runtime",
    "pii_detector",
    "skill_sandbox",
    "opensearch",
)


@dataclass(frozen=True, slots=True)
class Profile:
    key: ProfileKey
    requirements: dict[ComponentKey, Requirement]
    shared_storage: bool = False


def _profile(
    key: ProfileKey,
    *,
    required: tuple[ComponentKey, ...] = (),
    recommended: tuple[ComponentKey, ...] = (),
    shared_storage: bool = False,
) -> Profile:
    base: tuple[ComponentKey, ...] = ("database", "worker", "object_store")
    levels: dict[ComponentKey, Requirement] = {}
    for component in COMPONENTS:
        if component in base or component in required:
            levels[component] = "required"
        elif component in recommended:
            levels[component] = "recommended"
        else:
            levels[component] = "optional"
    return Profile(key, levels, shared_storage)


PROFILES: Final[dict[ProfileKey, Profile]] = {
    "minimal": _profile("minimal", recommended=("pgvector",)),
    "external_api": _profile("external_api", recommended=("pgvector", "mcp_runtime")),
    "gpu": _profile("gpu", recommended=("pgvector", "mcp_runtime", "pii_detector")),
    "kubernetes": _profile(
        "kubernetes",
        required=("pgvector", "mcp_runtime", "skill_sandbox"),
        shared_storage=True,
    ),
    "airgapped": _profile(
        "airgapped",
        required=("pgvector",),
        recommended=("mcp_runtime", "pii_detector", "skill_sandbox"),
    ),
}
