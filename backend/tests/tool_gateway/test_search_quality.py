"""A fixed synthetic benchmark with independently written questions and English search queries."""

import csv
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import HumanMessage
from langchain_core.tools import BaseTool, StructuredTool

from app.tool_gateway.names import with_key
from app.tool_gateway.search import KoreanToolRetriever


def _records(name: str) -> list[dict[str, str]]:
    with Path(__file__).with_name(name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def _catalog() -> tuple[list[BaseTool], dict[str, str]]:
    async def unused() -> None:
        raise AssertionError("Ranking a tool must not run it")

    tools: list[BaseTool] = []
    labels: dict[str, str] = {}
    for row in _records("synthetic_tools.csv"):
        label = f"{row['server']}/{row['name']}"
        name = with_key(row["name"], "mcp", f"mcp:synthetic:{label}")
        assert name not in labels, f"Ambiguous tool name for {label}"
        labels[name] = label
        tools.append(
            StructuredTool.from_function(
                coroutine=unused,
                name=name,
                description=row["description"],
                args_schema={"type": "object", "properties": {"item": {"type": "string"}}},
                metadata={"search_text": row["search_text"], "server_name": row["server"]},
            )
        )
    return tools, labels


def test_152_questions_find_at_least_143_correct_tools_in_the_top_five() -> None:
    tools, labels = _catalog()
    retriever = KoreanToolRetriever()
    questions = _records("synthetic_questions.csv")
    assert len({row["id"] for row in questions}) == len(questions) == 152
    missed: dict[str, str] = {}
    for row in questions:
        runtime = SimpleNamespace(state={"messages": [HumanMessage(row["korean"])]})
        hits = retriever.retrieve(row["english"], tools, runtime)
        if row["target"] not in {labels[hit.tool.name] for hit in hits[:5]}:
            missed[row["id"]] = row["target"]
    correct = len(questions) - len(missed)
    assert correct >= 143, f"Top five: {correct}/152. Missing tools: {missed}"
