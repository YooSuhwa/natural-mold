from __future__ import annotations

import hmac
from dataclasses import dataclass
from uuid import UUID

from app.models.conversation_run import ConversationRun

_PROOF_FIELD = "approval_receipt_proofs_v1"


@dataclass(frozen=True, slots=True)
class ApprovalReceipt:
    grant_id: UUID
    call_id: str
    tool_name: str
    resource_key: str
    grant_digest: str
    receipt_digest: str

    def _proofs(self, run: ConversationRun) -> dict[str, str]:
        from app.services.execution_contract.identity import fingerprints

        return fingerprints(
            [
                _PROOF_FIELD,
                str(run.tenant_id),
                str(run.org_id),
                str(run.user_id),
                str(run.conversation_id),
                str(run.parent_run_id),
                str(run.id),
                run.execution_contract_version,
                str(self.grant_id),
                self.call_id,
                self.tool_name,
                self.resource_key,
                self.grant_digest,
                self.receipt_digest,
            ]
        )

    def record(self, run: ConversationRun) -> None:
        metadata = run.metadata_json or {}
        previous = metadata.get(_PROOF_FIELD, [])
        if not isinstance(previous, list):
            raise ValueError("invalid_approval_receipt_proofs")
        proof = next(iter(self._proofs(run).values()))
        run.metadata_json = {**metadata, _PROOF_FIELD: [*previous, proof]}

    def matches(self, run: ConversationRun) -> bool:
        if run.execution_contract_version is None and run.owner_token is None:
            return self.receipt_digest == self.grant_digest
        recorded = (run.metadata_json or {}).get(_PROOF_FIELD)
        if not isinstance(recorded, list) or not recorded:
            return False
        candidates = self._proofs(run).values()
        return any(
            hmac.compare_digest(value, expected)
            for value in recorded
            if isinstance(value, str) and value.isascii() and len(value) == 64
            for expected in candidates
        )
