"""Resolve a registered output model and its reviewed per-image tariff."""

import asyncio
import base64
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from app.config import settings
from app.services import image_model_wire as wire
from app.services.execution_contract.identity import digest, fingerprints
from app.services.model_connections import connection_model
from app.skills.execution import execution_plans as p
from app.skills.execution.skill_images import Receipt


class ImageRate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    model_id: UUID
    provider: Literal["openai", "openai_compatible", "openrouter"]
    model: str = Field(pattern=r"^[A-Za-z0-9_./:-]{1,120}$")
    base_url: str = Field(pattern=r"^https://[A-Za-z0-9.-]+(/[A-Za-z0-9._-]+)*$")
    version: wire.Token
    maximum_usd: str = Field(pattern=wire.AMOUNT)
    fixed_usd: str = Field(pattern=wire.AMOUNT)
    expires_at: AwareDatetime
    sizes: tuple[wire.Size, ...] = Field(min_length=1)
    operations: tuple[Literal["generations", "edits", "chat"], ...] = Field(min_length=1)
    inline_result: Literal[True]
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_verified: Literal[True]
    lookup_only: bool = False


class FinalResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    request_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    model_id: UUID
    credential_id: UUID
    revision: str
    submission_id: wire.Token
    status: Literal["accepted", "not_accepted"]
    amount_usd: str = Field(pattern=wire.AMOUNT)
    billing_final: Literal[True]
    acceptance_final: Literal[True]
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


DEFAULT_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


async def connect(db, scope, binding, engine, base_url, model_name, secret, *, recovery=None):
    rates = await asyncio.to_thread(wire.contracts, settings.image_model_contracts_file, ImageRate)
    matches = [r for r in rates if (r.base_url, r.model) == (base_url, model_name)]
    if recovery:
        day, rate_hash, account_hash = recovery
        for rate in matches:
            original = RegisteredImage(rate, binding, engine, secret, day)
            if digest([original.name, original.account]) == account_hash and any(
                original.rate_for(k + ":" + v) == rate_hash
                for k, v in fingerprints(secret.get_secret_value()).items()
            ):
                return original
        return None
    matches = [r for r in matches if not r.lookup_only]
    if not matches:
        return None
    row = await connection_model(db, scope, [r.model_id for r in matches], "image")
    selected = [r for r in matches if r.model_id == row.id]
    if len(selected) != 1:
        return None
    rate = selected[0]
    if not 0 < Decimal(rate.fixed_usd) <= Decimal(rate.maximum_usd):
        return None
    endpoint = DEFAULT_BASES.get(rate.provider)
    if (
        row.provider != rate.provider
        or row.model_name != rate.model
        or (row.base_url or endpoint or "").removesuffix("/") != base_url
        or (endpoint and endpoint != base_url)
        or (rate.provider == "openrouter" and "chat" not in rate.operations)
        or (rate.provider == "openai" and "chat" in rate.operations)
        or ("chat" in rate.operations and rate.operations != ("chat",))
    ):
        return None

    return RegisteredImage(rate, binding, engine, secret)


@dataclass(frozen=True)
class RegisteredImage(wire.ImageRequest):
    contract: ImageRate
    binding: tuple[UUID, str]
    engine: str
    secret: SecretStr = field(repr=False)
    recovery_day: date | None = None

    @property
    def name(self):
        return self.contract.provider

    @property
    def account(self):
        return digest([self.base_url, str(self.binding[0])])

    @property
    def base_url(self):
        return self.contract.base_url

    @property
    def model(self):
        return self.contract.model

    @property
    def rate(self):
        return self.rate_for(p.fingerprint(self.secret.get_secret_value()))

    def rate_for(self, key):
        return digest([self.contract.model_dump(mode="json", exclude={"lookup_only"}), key])

    @property
    def maximum(self):
        return Decimal(self.contract.maximum_usd)

    @property
    def until(self):
        return self.contract.expires_at

    def _matches(self, request):
        if self.recovery_day or self.contract.lookup_only:
            return False
        if "chat" not in self.contract.operations:
            return super()._matches(request)
        prompt = request.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return False
        messages = [{"role": "user", "content": prompt}]
        body = {"model": self.model, "modalities": ["image", "text"], "messages": messages}
        if self.name != "openrouter":
            messages.insert(
                0,
                {
                    "role": "system",
                    "content": (
                        "Create the requested image. Return image data in the "
                        "response when the model supports it."
                    ),
                },
            )
            if not isinstance(request.get("payload"), dict):
                return False
            config = request["payload"].get("image_config")
            if (
                not isinstance(config, dict)
                or set(config) - {"image_size", "aspect_ratio"}
                or config.get("image_size") not in ("1K", "2K", "4K")
                or not isinstance(config.get("aspect_ratio", "1:1"), str)
                or not re.fullmatch(r"[1-9][0-9]?:[1-9][0-9]?", config.get("aspect_ratio", "1:1"))
            ):
                return False
            body["image_config"] = config
        return request == {
            "url": self.base_url + "/chat/completions",
            "model": self.model,
            "prompt": prompt,
            "references": [],
            "payload": body,
        }

    async def _result(self, key):
        if not self.recovery_day:
            return None
        records = await asyncio.to_thread(
            wire.contracts, settings.image_model_results_file, FinalResult
        )
        same = [r for r in records if r.request_key == key]
        if len(same) != 1:
            return None
        [result] = same
        if (
            result.model_id != self.contract.model_id
            or (result.credential_id, result.revision) != self.binding
        ):
            return None
        if (
            sum(
                1
                for r in records
                if r.credential_id == result.credential_id
                and r.submission_id == result.submission_id
            )
            != 1
        ):
            return None
        return result

    async def lookup(self, key):
        result = await self._result(key)
        if result and result.status == "accepted" and self.recovery_day:
            return Receipt(result.submission_id, Decimal(result.amount_usd), self.recovery_day, b"")
        return None

    async def rejection(self, key):
        result = await self._result(key)
        if result and result.status == "not_accepted" and Decimal(result.amount_usd) == 0:
            return digest(result.model_dump(mode="json"))
        return None

    async def send(self, key, request, files):
        body = self._body(request, files)
        p.require(self.until > datetime.now(UTC), "quote_expired")
        async with (
            wire.image_client() as client,
            client.stream("POST", request["url"], headers=self._headers(key), **body) as response,
        ):
            if "chat" in self.contract.operations:
                data = await wire.read_body(response, 29 * 1024**2)
                inline = _chat_image(data)
            else:
                inline = await wire.inline_image(response)
        p.require(inline, "provider_unknown")
        return Receipt(key, Decimal(self.contract.fixed_usd), datetime.now(UTC).date(), inline)


def _chat_image(data):
    try:
        [choice] = data["choices"]
        [image] = choice["message"]["images"]
        url = image["image_url"]["url"]
        prefix, encoded = url.split(",", 1)
        if re.fullmatch("data:image/(png|jpeg|webp);base64", prefix):
            return base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError, AttributeError, KeyError):
        pass
    return b""
