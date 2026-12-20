import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.auth.jwt import decode_transaction, encode_transaction
from app.authz.analytics import Access
from app.exceptions import AppError
from app.schemas.analytics import Filters, Page

AUDIENCE = "analytics.v1.page"
TTL = timedelta(minutes=15)


def stale():
    return AppError(
        code="analytics_stale",
        status=409,
        message="조회 기준이 바뀌었습니다. 처음부터 다시 확인해 주세요.",
    )


@dataclass(frozen=True)
class Window:
    now: datetime
    zone: ZoneInfo
    days: int
    offset: int = 0
    digest: str | None = None

    @classmethod
    def read(cls, q: Filters, zone: ZoneInfo):
        current = datetime.now(UTC)
        stamp = (q.as_of or current).astimezone(UTC)
        offset, digest = 0, None
        if isinstance(q, Page) and q.cursor is not None:
            cursor = decode_transaction(q.cursor, audience=AUDIENCE)
            if not cursor:
                raise stale()
            fixed = datetime.fromisoformat(str(cursor["at"]))
            if q.as_of and stamp != fixed:
                raise stale()
            stamp = fixed
            offset, digest = cursor["offset"], cursor["digest"]
            if not isinstance(offset, int) or not isinstance(digest, str):
                raise stale()
        if stamp > current or current - stamp > TTL:
            raise stale()
        return cls(stamp, zone, int(q.period[:-1]), offset, digest)

    @property
    def end(self):
        return self.now.astimezone(self.zone)

    @property
    def start(self):
        return datetime.combine(
            self.end.date() - timedelta(days=self.days - 1), time.min, self.zone
        )

    @property
    def shift(self):
        return timedelta(days=self.days)

    def describe(self):
        return {
            "period": f"{self.days}d",
            "timezone": self.zone.key,
            "from": self.start.isoformat(),
            "to_exclusive": self.end.isoformat(),
            "as_of": self.now,
            "previous_from": (self.start - self.shift).isoformat(),
            "previous_to_exclusive": (self.end - self.shift).isoformat(),
        }

    def page(self, items: list, q: Page, access: Access):
        data = [
            access.ctx.user_id,
            access.scope,
            self.describe(),
            q.model_dump(exclude={"cursor", "as_of"}),
            items,
        ]
        digest = hashlib.sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()
        if self.digest and digest != self.digest:
            raise stale()
        end = self.offset + q.limit
        token = None
        if end < len(items):
            token = encode_transaction(
                {"at": self.now.isoformat(), "digest": digest, "offset": end},
                audience=AUDIENCE,
                ttl=TTL,
            )
        return {"items": items[self.offset : end], "total": len(items), "next_cursor": token}


def utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)
