"""One synchronous APIMaster image submission and read-only reconciliation."""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from app.services.execution_contract.identity import ContractError, digest, fingerprints
from app.services.image_model_wire import (
    AMOUNT,
    ImageRequest,
    Size,
    Token,
    contracts,
    image_client,
    inline_image,
    read_body,
)
from app.skills.execution import execution_plans as p
from app.skills.execution.skill_images import Receipt

BASE = "https://apimaster.ai/v1"
MODEL = "gpt-image-2"
RECEIPT = BASE + "/image-submissions/by-key"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    credential_id: UUID
    revision: str = Field(min_length=1, max_length=128)
    account: Token
    version: Token
    maximum_usd: str = Field(pattern=AMOUNT)
    expires_at: AwareDatetime
    sizes: tuple[Size, ...] = Field(min_length=1)
    operations: tuple[Literal["generations", "edits"], ...] = Field(min_length=1)
    inline_result: Literal[True]
    lookup_only: bool = False
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def legacy_contracts(path: str):
    return contracts(path, Contract)


def _ids(response):
    return tuple(
        response.headers.get(header, "")
        for header in ("X-Image-Submission-Id", "X-Original-Request-Id")
    )


async def _result(client, headers, ids):
    try:
        async with client.stream("GET", RECEIPT + "/response", headers=headers) as response:
            if _ids(response) != ids:
                return b""
            return await inline_image(response)
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        pass
    return b""


@dataclass(frozen=True)
class APIMaster(ImageRequest):
    contract: Contract
    engine: str
    secret: SecretStr = field(repr=False)
    recovery_day: date | None = None
    name = "apimaster"
    base_url = BASE
    model = MODEL

    @property
    def account(self):
        return self.contract.account

    @property
    def binding(self):
        return self.contract.credential_id, self.contract.revision

    def _rate(self, fingerprint):
        return digest([self.contract.model_dump(mode="json", exclude={"lookup_only"}), fingerprint])

    @property
    def rate(self):
        return self._rate(p.fingerprint(self.secret.get_secret_value()))

    def matches_rate(self, rate):
        candidates = fingerprints(self.secret.get_secret_value())
        return any(rate == self._rate(key + ":" + value) for key, value in candidates.items())

    @property
    def maximum(self):
        return Decimal(self.contract.maximum_usd)

    @property
    def until(self):
        return self.contract.expires_at

    async def send(self, key, request, files):
        body = self._body(request, files)
        p.require(self.until > datetime.now(UTC), "quote_expired")
        async with (
            image_client() as client,
            client.stream("POST", request["url"], headers=self._headers(key), **body) as response,
        ):
            posted = _ids(response)
            inline = await inline_image(response)
        receipt = await self._lookup(key, posted, inline=inline if all(posted) else b"")
        if not isinstance(receipt, Receipt):
            raise ContractError("provider_unknown")
        return receipt

    async def lookup(self, key):
        result = await self._lookup(key, ("", ""))
        return result if isinstance(result, Receipt) else None

    async def rejection(self, key):
        if not self.recovery_day:
            return None
        value = await self._lookup(key, ("", ""), rejection=True)
        return value if isinstance(value, str) else None

    async def _lookup(self, key, posted, *, rejection=False, inline=b""):
        headers = self._headers(key)
        try:
            async with image_client() as client:
                async with client.stream("GET", RECEIPT, headers=headers) as response:
                    ids = _ids(response)
                    if any(
                        not re.fullmatch(r"[a-zA-Z0-9._:-]{1,256}", v) or (prior and prior != v)
                        for v, prior in zip(ids, posted, strict=True)
                    ):
                        return None
                    data = (await read_body(response, 65536)).get("data")
                if not isinstance(data, dict) or data.get("billing_final", True) is not True:
                    return None
                billing = data.get("customer_billing")
                if (
                    not isinstance(billing, dict)
                    or billing.get("final") is not True
                    or billing.get("currency", "USD") != "USD"
                ):
                    return None
                amount = billing.get("net_amount")
                if not isinstance(amount, str) or not re.fullmatch(AMOUNT, amount):
                    return None
                if rejection:
                    if (
                        data.get("status") == "not_accepted"
                        and data.get("acceptance_final") is True
                        and data.get("billing_status") == "final_zero"
                        and all(
                            data.get(k) is True
                            for k in ("billing_final", "new_submission_safe", "retry_safe")
                        )
                        and type(data.get("net_charge")) is int
                        and data["net_charge"] == 0
                        and Decimal(amount) == 0
                    ):
                        return digest([self.name, self.account, key, ids, data])
                    return None
                if data.get("status") != "accepted":
                    return None
                result = b"" if self.recovery_day else inline or await _result(client, headers, ids)
                return Receipt(
                    ids[0], Decimal(amount), self.recovery_day or datetime.now(UTC).date(), result
                )
        except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
            return None
