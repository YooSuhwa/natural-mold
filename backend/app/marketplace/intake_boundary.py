"""A consumes only locked server-side D evidence, never inspection fields from install input."""

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.marketplace.dependency_plans import conflict, pending
from app.models.installation_plan import InstallationDependency
from app.services.tenants.versioning import utc_timestamp


@dataclass(frozen=True)
class Intake:
    plan_id: UUID
    intake_id: UUID
    required: bool
    hold_state: str
    status: int
    report_digest: str | None = None
    decision_digest: str | None = None
    installation_id: UUID | None = None
    revision_id: UUID | None = None
    expires_at: datetime | None = None


def verify_locked(row: InstallationDependency, receipt: Intake | None, now: datetime) -> None:
    if row.kind != "skill" or not receipt or not row.intake_id:
        raise pending(row.plan_id)
    if (row.plan_id, row.intake_id, row.required) != (
        receipt.plan_id,
        receipt.intake_id,
        receipt.required,
    ):
        raise conflict()
    if (
        receipt.status != 201
        or receipt.hold_state != "clear"
        or not receipt.installation_id
        or not receipt.revision_id
        or not receipt.expires_at
        or utc_timestamp(receipt.expires_at) <= now
    ):
        raise pending(row.plan_id)
    if (
        not re.fullmatch("[a-f0-9]{64}", row.report_digest or "")
        or not re.fullmatch("[a-f0-9]{64}", row.decision_digest or "")
        or (row.report_digest, row.decision_digest)
        != (receipt.report_digest, receipt.decision_digest)
        or row.skill_revision_id != receipt.revision_id
        or row.installation_id != receipt.installation_id
    ):
        raise conflict()
