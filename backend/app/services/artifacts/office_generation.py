"""Small controlled document specs. Never pass command flags or paths from a request."""

import asyncio
import json
import re
from typing import Annotated, Literal

from defusedxml import ElementTree
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.schemas.document_editing import EditorInput
from app.services.artifacts import document_engine, document_output, office_checks
from app.services.document_jobs import DOCUMENT_MIMES, document_mime

Text = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f]+$")]


class Word(EditorInput):
    kind: Literal["docx"]
    paragraphs: list[Text] = Field(min_length=1, max_length=100)


class Slide(EditorInput):
    title: Annotated[Text, Field(max_length=22)]
    lines: list[Annotated[Text, Field(max_length=30)]] = Field(min_length=1, max_length=5)


class Slides(EditorInput):
    kind: Literal["pptx"]
    slides: list[Slide] = Field(min_length=1, max_length=30)


class Formula(EditorInput):
    formula: str = Field(pattern=r"^([A-Z]\d{1,3}\*[A-Z]\d{1,3}|SUM\([A-Z]\d{1,3}:[A-Z]\d{1,3}\))$")


class Sheet(EditorInput):
    kind: Literal["xlsx"]
    sheet: str = Field(pattern=r"^[가-힣a-zA-Z0-9 _-]{1,31}$")
    rows: list[
        Annotated[
            list[
                Text | Annotated[int, Field(strict=True, ge=-(10**12), le=10**12)] | Formula | None
            ],
            Field(min_length=1, max_length=26),
        ]
    ] = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def typed_cells(self):
        if any(isinstance(v, str) and v.lstrip().startswith("=") for row in self.rows for v in row):
            raise ValueError("Use a typed formula")
        return self


class OfficeRequest(document_output.OutputRequest):
    title: str = Field(
        min_length=1, max_length=64, pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]*$"
    )
    document: Word | Slides | Sheet = Field(discriminator="kind")


def page(slide: Slide) -> dict:
    elements = []
    for i, text in enumerate([slide.title, *slide.lines]):
        elements.append(
            {
                "type": "text",
                "x": 60,
                "y": 45 + i * 73,
                "w": 830,
                "h": 65,
                "paragraphs": [
                    {
                        "runs": [
                            {
                                "text": text,
                                "sizePt": 24 if not i else 17,
                                "bold": not i,
                                "color": "#123248",
                                "font": "NanumGothic",
                            }
                        ]
                    }
                ],
            }
        )
    return {"background": "#FFFFFF", "elements": elements}


def prepare(req: OfficeRequest) -> tuple[str, bytes]:
    doc = req.document
    if isinstance(doc, Word):
        if any(re.search(r"[\[\]<>*_~`\\]|^\s*(?:[#>+-]|\d+\.)", p) for p in doc.paragraphs):
            raise HTTPException(422, "UNSUPPORTED_MARKUP")
        return "md", ("\n\n".join(["# " + req.title, *doc.paragraphs])).encode()
    if isinstance(doc, Slides):
        spec = {"pages": [page(s) for s in doc.slides]}
    else:
        rows = [["=" + v.formula if isinstance(v, Formula) else v for v in row] for row in doc.rows]
        spec = {"sheets": [{"name": doc.sheet, "rows": rows}]}
    return "json", json.dumps(spec, ensure_ascii=False).encode()


def verify(req: OfficeRequest, data: bytes) -> None:
    doc = req.document
    ext = doc.kind
    document_mime("result." + ext, DOCUMENT_MIMES[ext], data)
    parts = office_checks.check_office(data, ext)

    def texts(path):
        return [t.text for t in ElementTree.fromstring(parts[path]).findall(".//{*}t") if t.text]

    if isinstance(doc, Word):
        if texts("word/document.xml") != [req.title, *doc.paragraphs]:
            raise ValueError("Word content mismatch")
    elif isinstance(doc, Slides):
        if len(ElementTree.fromstring(parts["ppt/presentation.xml"]).findall(".//{*}sldId")) != len(
            doc.slides
        ):
            raise ValueError("Slide count mismatch")
        for i, s in enumerate(doc.slides, 1):
            if texts(f"ppt/slides/slide{i}.xml") != [s.title, *s.lines]:
                raise ValueError("Slide content mismatch")
    else:
        name, cells, formulas = office_checks.sheet_values(parts)
        expected = {}
        for r, row in enumerate(doc.rows, 1):
            for c, value in enumerate(row):
                if value is not None:
                    expected[f"{chr(65 + c)}{r}"] = (
                        "=" + value.formula if isinstance(value, Formula) else str(value)
                    )
        actual = {
            a: "=" + formulas[a] if a in formulas else v
            for a, v in cells.items()
            if v or a in formulas
        }
        if name != doc.sheet or actual != expected:
            raise ValueError("Cell mismatch")


async def build_document(body: OfficeRequest) -> bytes:
    ext = body.document.kind
    source, payload = prepare(body)
    result = await document_engine.run("create", source, ext, payload)
    try:
        await asyncio.to_thread(verify, body, result)
    except ValueError:
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED") from None
    return result


async def generate(db: AsyncSession, context: OrgContext, body: OfficeRequest):
    ext = body.document.kind

    return await document_output.publish(
        db,
        context,
        body,
        operation="office_generation",
        name=f"{body.title}.{ext}",
        mime=DOCUMENT_MIMES[ext],
        build=lambda: build_document(body),
        metadata={"engine": settings.document_engine_image, "spec_revision": 1},
    )
