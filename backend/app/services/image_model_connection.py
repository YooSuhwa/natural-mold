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
from sqlalchemy import select

from app.agent_runtime import execution_plans as p
from app.agent_runtime.skill_images import Receipt
from app.authz.model_access import require_company_model
from app.authz.resource_gate import LLM_MODEL, gate_row
from app.authz.runtime import runtime_authz
from app.config import settings
from app.models.model import Model
from app.services import image_model_wire as wire
from app.services.execution_contract.identity import digest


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
    lookup_only: Literal[False] = False


DEFAULT_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


async def connect(db, scope, binding, engine, base_url, model_name, secret):
    rates = await asyncio.to_thread(wire.contracts, settings.image_model_contracts_file, ImageRate)
    matches = [r for r in rates if (r.base_url, r.model) == (base_url, model_name)]
    if len(matches) != 1:
        return None
    rate = matches[0]
    if not 0 < Decimal(rate.fixed_usd) <= Decimal(rate.maximum_usd):
        return None
    row = await db.scalar(
        select(Model)
        .filter_by(id=rate.model_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not row
        or not row.is_visible
        or row.kind != "chat"
        or "image" not in (row.output_modalities or [])
    ):
        return None
    endpoint = DEFAULT_BASES.get(rate.provider)
    if (
        row.provider != rate.provider
        or row.model_name != rate.model
        or (row.base_url or endpoint or "").removesuffix("/") != base_url
        or (endpoint and endpoint != base_url)
        or (rate.provider == "openrouter") != ("chat" in rate.operations)
        or ("chat" in rate.operations and rate.operations != ("chat",))
    ):
        return None

    async def visible():
        return require_company_model(row, scope.tenant_id)

    await gate_row(runtime_authz(), db, scope, LLM_MODEL, row.id, "can_use", visible)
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
        return digest(
            [self.contract.model_dump(mode="json"), p.fingerprint(self.secret.get_secret_value())]
        )

    @property
    def maximum(self):
        return Decimal(self.contract.maximum_usd)

    @property
    def until(self):
        return self.contract.expires_at

    def _matches(self, request):
        if self.name != "openrouter":
            return super()._matches(request)
        prompt = request.get("prompt")
        return (
            isinstance(prompt, str)
            and bool(prompt.strip())
            and request
            == {
                "url": self.base_url + "/chat/completions",
                "model": self.model,
                "prompt": prompt,
                "references": [],
                "payload": {
                    "model": self.model,
                    "modalities": ["image", "text"],
                    "messages": [{"role": "user", "content": prompt}],
                },
            }
        )

    async def lookup(self, key):
        return None

    async def send(self, key, request, files):
        body = self._body(request, files)
        p.require(self.until > datetime.now(UTC), "quote_expired")
        async with (
            wire.image_client() as client,
            client.stream("POST", request["url"], headers=self._headers(key), **body) as response,
        ):
            if self.name == "openrouter":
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
