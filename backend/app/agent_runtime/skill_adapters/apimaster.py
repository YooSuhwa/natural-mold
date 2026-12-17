"""One synchronous APIMaster image submission and read-only reconciliation."""

import base64
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from PIL import Image
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, TypeAdapter

from app.agent_runtime import execution_plans as p
from app.agent_runtime.skill_images import Receipt
from app.outbound.client import outbound_http_client
from app.services.execution_contract.identity import ContractError, digest, fingerprints

BASE = "https://apimaster.ai/v1"
MODEL = "gpt-image-2"
RECEIPT = BASE + "/image-submissions/by-key"
AMOUNT = r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,8})?$"
Token = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
Size = Annotated[str, Field(pattern=r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")]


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


def contracts(path: str):
    source = Path(path)
    if not source.is_absolute() or not source.is_file():
        return []
    with source.open("rb") as f:
        raw = f.read(1024**2 + 1)
    if len(raw) > 1024**2:
        return []
    json.loads(raw, object_pairs_hook=_unique_fields)
    return TypeAdapter(list[Contract]).validate_json(raw)


def _verify_image(data: bytes, mime: str):
    p.require(0 < len(data) <= 20 * 1024**2)
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as im:
        p.require(im.get_format_mimetype() == mime and im.width * im.height <= 20_000_000)
        im.verify()


def _ids(response):
    return tuple(
        response.headers.get(header, "")
        for header in ("X-Image-Submission-Id", "X-Original-Request-Id")
    )


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate fields")
    return obj


async def _read(response, limit):
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        return {}
    raw = bytearray()
    async for chunk in response.aiter_bytes():
        if len(raw) + len(chunk) > limit:
            return {}
        raw.extend(chunk)
    data = json.loads(raw, object_pairs_hook=_unique_fields)
    return data if isinstance(data, dict) else {}


async def _inline(response):
    try:
        data = (await _read(response, 29 * 1024**2)).get("data")
        if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
            encoded = data[0].get("b64_json")
            if isinstance(encoded, str):
                return base64.b64decode(encoded, validate=True)
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        pass
    return b""


async def _result(client, headers, ids):
    try:
        async with client.stream("GET", RECEIPT + "/response", headers=headers) as response:
            if _ids(response) != ids:
                return b""
            return await _inline(response)
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        pass
    return b""


@dataclass(frozen=True)
class APIMaster:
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

    def accepts(self, request, files):
        try:
            self._body(request, files)
        except (OSError, ValueError, ContractError, Image.DecompressionBombError, SyntaxError):
            return False
        return True

    def _matches(self, request):
        if (
            self.recovery_day
            or self.contract.lookup_only
            or set(request) != {"url", "model", "prompt", "payload", "references"}
        ):
            return False
        prompt = request["prompt"]
        refs = request["references"]
        if (
            request["model"] != MODEL
            or not isinstance(prompt, str)
            or not prompt.strip()
            or not isinstance(refs, list)
            or len(refs) > 4
        ):
            return False
        op = "edits" if refs else "generations"
        if op not in self.contract.operations or request["url"] != BASE + "/images/" + op:
            return False
        body = request["payload"]
        if not refs:
            return (
                isinstance(body, dict)
                and body.get("size") in self.contract.sizes
                and body == {"model": MODEL, "prompt": prompt, "size": body["size"]}
            )
        if (
            not isinstance(body, list)
            or len(body) != 3 + len(refs)
            or not all(isinstance(part, list) and len(part) == 4 for part in body + refs)
        ):
            return False
        return (
            body[2][3] in self.contract.sizes
            and body[:3]
            == [
                ["model", None, "text/plain", MODEL],
                ["prompt", None, "text/plain", prompt],
                ["size", None, "text/plain", body[2][3]],
            ]
            and all(
                part[0] == ("image" if len(refs) == 1 else "image[]")
                and part[2] in ("image/png", "image/jpeg", "image/webp")
                and part[1]
                == f"source-{i}."
                + {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[part[2]]
                and ref[2] == part[3]
                for i, (ref, part) in enumerate(zip(refs, body[3:], strict=True))
            )
        )

    def _body(self, request, files) -> dict[str, Any]:
        p.require(
            self._matches(request)
            and sum(map(len, files.values())) <= 20 * 1024**2
            and list(files) == [r[0] for r in request["references"]]
        )
        body = request["payload"]
        if not files:
            return {"json": body}
        parts = [(name, (None, text, mime)) for name, _, mime, text in body[:3]]
        for data, (name, filename, mime, sha) in zip(files.values(), body[3:], strict=True):
            p.require(hashlib.sha256(data).hexdigest() == sha)
            _verify_image(data, mime)
            parts.append((name, (filename, data, mime)))
        return {"files": parts}

    def _headers(self, key):
        p.require(re.fullmatch("[a-f0-9]{64}", key))
        return {
            "Authorization": "Bearer " + self.secret.get_secret_value(),
            "Idempotency-Key": key,
            "Accept-Encoding": "identity",
        }

    async def send(self, key, request, files):
        body = self._body(request, files)
        p.require(self.until > datetime.now(UTC), "quote_expired")
        async with (
            _client() as client,
            client.stream("POST", request["url"], headers=self._headers(key), **body) as response,
        ):
            posted = _ids(response)
            inline = await _inline(response)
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
            async with _client() as client:
                async with client.stream("GET", RECEIPT, headers=headers) as response:
                    ids = _ids(response)
                    if any(
                        not re.fullmatch(r"[a-zA-Z0-9._:-]{1,256}", v) or (prior and prior != v)
                        for v, prior in zip(ids, posted, strict=True)
                    ):
                        return None
                    data = (await _read(response, 65536)).get("data")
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


def _client():
    return outbound_http_client(
        https_only=True,
        ssrf_guard=True,
        environment_proxies=False,
        follow_redirects=False,
        timeout=180,
    )
