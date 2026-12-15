"""Positions describe a user's selection in one rendition; they never grant write access."""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_ANNOTATIONS = 8
Position = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]


class DocumentAnnotation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    number: int = Field(strict=True, ge=1, le=MAX_ANNOTATIONS)
    quote: str = Field(min_length=1, max_length=2000)
    comment: str | None = Field(default=None, max_length=2000)
    start: Position
    end: Position
    page: int | None = Field(default=None, strict=True, ge=1, le=10000)
    sheet: str | None = Field(default=None, min_length=1, max_length=255)
    cells: str | None = Field(
        default=None, pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$"
    )

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        if not self.quote.strip() or bool(self.sheet) != bool(self.cells):
            raise ValueError("Incomplete selection")
        if self.sheet and self.page:
            raise ValueError("Choose one kind of document location")
        if self.end <= self.start and ":" not in (self.cells or ""):
            raise ValueError("Empty range")
        return self


class DocumentAnnotations(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version_number: int = Field(strict=True, ge=1, le=2**31 - 1)
    items: tuple[DocumentAnnotation, ...] = Field(min_length=1, max_length=MAX_ANNOTATIONS)

    @model_validator(mode="after")
    def unique_ranges(self) -> Self:
        locations = {(n.page, n.sheet, n.cells, n.start, n.end) for n in self.items}
        if len(locations) != len(self.items) or len({n.number for n in self.items}) != len(
            self.items
        ):
            raise ValueError("Repeated selection")
        return self

    def public(self) -> dict:
        return self.model_dump(mode="json", exclude_none=True)

    def byte_size(self) -> int:
        return len(self.model_dump_json(exclude_none=True).encode())
