from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

NAME = "moldy_visualize"


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    label: str = Field(min_length=1, max_length=72)
    value: int | float = Field(ge=-(2**53 - 1), le=2**53 - 1)


class VisualRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["line", "bar", "table"]
    title: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=48)
    unit: str = Field(min_length=1, max_length=48)
    points: list[Point] = Field(min_length=1, max_length=50)


def project(raw: str) -> list[dict]:
    try:
        data = VisualRequest.model_validate_json(raw)
    except ValidationError:
        return []
    points = [p.model_dump() for p in data.points]
    if data.kind == "table":
        return [
            {
                "ui_type": "data_table",
                "title": data.title,
                "columns": [
                    {"key": "label", "header": data.category},
                    {"key": "value", "header": data.unit},
                ],
                "rows": points,
            }
        ]
    return [
        {
            "ui_type": "chart",
            "title": data.title,
            "chartType": data.kind,
            "xLabel": data.category,
            "yLabel": data.unit,
            "series": points,
        }
    ]
