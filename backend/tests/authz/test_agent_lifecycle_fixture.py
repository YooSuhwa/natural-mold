"""Contracts for the reusable B08 lifecycle graph fixture."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_ROOT = BACKEND_ROOT.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_ROOT))

from postgres_runner_contract import (  # noqa: E402
    DsnContractError,
    LaneDsns,
    parse_lane_dsns,
)

from tests.authz.agent_lifecycle_fixture import (  # noqa: E402
    LifecycleActors,
    LifecycleGraph,
    LifecycleSentinel,
)

pytestmark = pytest.mark.integration


def test_agent_lifecycle_fixture_module_exists() -> None:
    module_name = "tests.authz.agent_lifecycle_fixture"

    specification = importlib.util.find_spec(module_name)

    assert specification is not None


@pytest.mark.parametrize(
    ("dsns", "reason"),
    [
        (
            LaneDsns(
                "postgresql+asyncpg://runner:dummy@127.0.0.1:49152/moldy",
                "postgresql://runner:dummy@127.0.0.1:49152/moldy",
                "postgresql+psycopg://runner:dummy@127.0.0.1:49152/moldy",
            ),
            "unsafe_database",
        ),
        (
            LaneDsns(
                "postgresql+asyncpg://runner:dummy@127.0.0.1:49152/moldy_pg_lane_one",
                "postgresql://runner:dummy@127.0.0.1:49152/moldy_pg_lane_two",
                "postgresql+psycopg://runner:dummy@127.0.0.1:49152/moldy_pg_lane_one",
            ),
            "target_mismatch",
        ),
    ],
)
def test_lifecycle_dsn_contract_rejects_unsafe_or_mismatched_targets_before_connection(
    dsns: LaneDsns,
    reason: str,
) -> None:
    with pytest.raises(DsnContractError, match=f"^{reason}$"):
        parse_lane_dsns(dsns)


def test_lifecycle_fixture_exposes_locking_identity_and_graph_ids() -> None:
    ids = [uuid4() for _ in range(25)]
    actors = LifecycleActors(*ids[:10])
    graph = LifecycleGraph(
        tenant_id=actors.tenant_id,
        org_id=actors.org_id,
        root_owner_id=actors.owner_one_id,
        child_owner_id=actors.owner_two_id,
        root_agent_id=ids[10],
        child_agent_ids=(ids[11], ids[12]),
        conversation_ids=(ids[13], ids[14], ids[15]),
        run_ids=(ids[16], ids[17], ids[18]),
        input_ids=(ids[19],),
        attachment_id=ids[20],
        artifact_id=ids[21],
        artifact_version_ids=(ids[22], ids[23]),
        api_run_id=ids[17],
        trigger_run_id=ids[18],
        share_link_id=ids[24],
        mcp_binding_id=ids[20],
        checkpoint_ids=("checkpoint-root", "checkpoint-branch"),
        attachment_path=Path("attachment.bin"),
        artifact_version_paths=(Path("artifact-v1.bin"), Path("artifact-v2.bin")),
    )

    selected = (
        graph.root_agent_id,
        graph.child_agent_ids,
        graph.root_owner_id,
        graph.child_owner_id,
        graph.tenant_id,
        graph.org_id,
        graph.conversation_ids,
        graph.run_ids,
        graph.input_ids,
    )

    assert len(set(ids[:20])) == 20
    assert selected[0] not in selected[1]
    assert selected[2] != selected[3]
    assert len(selected[6]) == 3
    assert len(selected[7]) == 3
    assert len(selected[8]) == 1


def test_lifecycle_sentinel_records_observed_phases_without_provider_inference() -> None:
    sentinel = LifecycleSentinel()

    for stage in (
        "prepared",
        "registered",
        "started",
        "cancel-signaled",
        "terminal-ACK",
    ):
        sentinel.observe(stage)

    assert sentinel.observed_stage_counts == (1, 1, 1, 1, 1)
    assert sentinel.cancel_signaled == sentinel.terminal_ack == 1
    assert sentinel.provider_invocations == 0
