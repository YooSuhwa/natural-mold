"""Small, declarative studio inputs. No filesystem paths, executable markup or formulas."""

from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from app.schemas.document_editing import EditorInput

Title = Annotated[str, StringConstraints(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,39}$")]
Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=12, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Heading = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=26, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Caption = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=50, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Sentence = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=86, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Count = Annotated[int, Field(strict=True, ge=0, le=999999)]
ImageName = Annotated[
    str, Field(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,99}\.(png|jpg|jpeg)$")
]


class Analysis(EditorInput):
    studio: Literal[1]
    kind: Literal["xlsx"]
    period: Heading
    note: Caption
    headers: tuple[Label, Label, Label, Label, Label, Label]
    rows: list[tuple[Label, Count, Count, Count, Count]] = Field(min_length=2, max_length=8)
    total: bool = False

    @model_validator(mode="after")
    def distinct(self) -> Self:
        labels = [row[0] for row in self.rows]
        if len(set(self.headers)) != 6 or len(set(labels)) != len(labels) or "합계" in labels:
            raise ValueError("열 이름과 항목 이름은 각각 고유해야 합니다.")
        return self

    def body(self) -> list[list[str | int]]:
        return [[label, b, c, b * c, e, f] for label, b, c, e, f in self.rows]

    def sums(self) -> tuple[int, int, int]:
        return (
            sum(r[1] for r in self.rows),
            sum(r[1] * r[2] for r in self.rows),
            sum(r[3] for r in self.rows),
        )


class Evidence(EditorInput):
    source: Heading
    finding: Caption


class Step(EditorInput):
    period: Label
    action: Heading
    check: Heading
    detail: Caption | None = None


class Source(EditorInput):
    workbook: str = Field(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,39}\.xlsx$")
    image: ImageName | None = None


class Topic(EditorInput):
    title: Heading
    lead: Sentence
    points: tuple[tuple[Label, Sentence], tuple[Label, Sentence], tuple[Label, Sentence]]
    recommendation: Sentence


class Report(Source):
    topics: tuple[Topic, Topic, Topic, Topic] | None = None
    studio: Literal[1]
    kind: Literal["hwpx"]
    headline: Heading
    summary: Sentence
    evidence: tuple[Evidence, Evidence]
    focus: Label
    insight: Sentence
    steps: tuple[Step, Step, Step]
    decision: Caption


class Deck(Source):
    studio: Literal[1]
    kind: Literal["pptx"]
    report: str = Field(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,39}\.hwpx$")
    detail_image: ImageName | None = None
    titles: tuple[Heading, Heading, Heading, Heading, Heading, Heading]


class Draft(EditorInput):
    title: Title
    document: Analysis | Report | Deck = Field(discriminator="kind")
