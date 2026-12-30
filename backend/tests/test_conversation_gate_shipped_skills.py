"""A shipped skill's own guide reads the same in a protected chat; people's text does not."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import GrepMatch
from deepagents.backends.utils import format_content_with_line_numbers, format_grep_matches
from langchain_core.messages import AIMessage, HumanMessage

from app.conversation_gate import shipped_skills
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.marketplace.document_skills import STUDIO_LISTINGS
from app.skills.prompt import build_skills_prompt
from tests.test_conversation_gate_model import _build_agent, _config, _RecordingModel, _step

PACKAGES = Path(__file__).parents[1] / "app" / "seed" / "system_skill_packages"
POLICY = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
BLOCK = replace(POLICY, action="block")
STILL_BLOCKED = "patent-hwpx-generator/scripts/generate_hwpx.py"
GUIDES = ("hwpx-studio", "pptx-studio", "xlsx-studio", "image-generation")
BOTH = pytest.mark.parametrize("policy", [POLICY, BLOCK], ids=["redact", "block"])


def _guide(skill: str, name: str = "SKILL.md") -> str:
    return (PACKAGES / skill / name).read_text(encoding="utf-8")


def _line(skill: str, part: str) -> str:
    return next(line for line in _guide(skill).split("\n") if part in line)


async def _blocked(policy: GatePolicy, text: str) -> bool:
    try:
        await inspect_text(policy, text)
    except GateRejected as error:
        assert error.reason is GateReason.POLICY_BLOCKED
        return True
    return False


@BOTH
@pytest.mark.parametrize(
    "path",
    sorted(
        path.relative_to(PACKAGES).as_posix()
        for path in PACKAGES.rglob("*")
        if path.suffix in (".md", ".json", ".py", ".cjs", ".toml")
        and path.relative_to(PACKAGES).as_posix() != STILL_BLOCKED
    ),
)
async def test_every_shipped_file_reads_unchanged(policy: GatePolicy, path: str) -> None:
    text = _guide("", path)
    matches: list[GrepMatch] = [
        {"path": path, "line": number, "text": line}
        for number, line in enumerate(text.split("\n"), 1)
    ]
    around: list[GrepMatch] = [
        {**match, "context_before": [{"line": match["line"] - 1, "text": before["text"]}]}
        for before, match in pairwise(matches)
    ]
    found = [format_grep_matches(m, "content") for m in (matches, around[1::3])]
    for seen in (text, format_content_with_line_numbers(text), *found):
        assert await inspect_text(policy, seen) == seen


async def test_a_script_with_a_web_address_is_still_blocked() -> None:
    text = _guide("", STILL_BLOCKED)
    assert await _blocked(BLOCK, text)
    safe = await inspect_text(POLICY, text)
    kept = re.escape(safe).replace(re.escape("[URL]"), r"http://[^\s\"]+")
    assert safe != text and re.fullmatch(kept, text)


@BOTH
async def test_the_list_of_shipped_skills_reads_unchanged(policy: GatePolicy) -> None:
    skills = [{"name": n, "slug": s, "description": d} for s, (n, d) in STUDIO_LISTINGS.items()]
    skills += [
        {"name": s, "slug": s, "description": _line(s, "description: ")[len("description: ") :]}
        for s in GUIDES
    ]
    listed = build_skills_prompt(skills)
    assert await inspect_text(policy, listed) == listed


@pytest.mark.parametrize(
    ("skill", "part"), [("hwpx-studio", "사진과 쪽별"), ("xlsx-studio", "사실과 추정치")]
)
async def test_one_more_letter_makes_a_guide_line_ordinary_text(skill: str, part: str) -> None:
    line = _line(skill, part)
    assert not await _blocked(BLOCK, line)
    assert await inspect_text(POLICY, line) == line
    for changed in (line + "가", line.replace(part, part + "들"), "김민수  " + line):
        assert await _blocked(BLOCK, changed)
        assert await inspect_text(POLICY, changed) != changed


async def test_a_major_or_a_name_that_someone_wrote_stays_hidden() -> None:
    text = "사진과 졸업생 김민수의 자료를 확인합니다."
    assert await _blocked(BLOCK, text)
    guide = _guide("hwpx-studio")
    safe = await inspect_text(POLICY, f"{text}\n{guide}")
    assert safe.endswith(guide)
    assert "김민수" not in safe and not safe.startswith("사진과")


async def test_rules_set_for_names_still_apply_to_a_shipped_guide() -> None:
    line = _line("xlsx-studio", "사실과 추정치")
    assert await _blocked(replace(POLICY, entity_actions=(("PERSON", "block"),)), line)
    minimum = CompanyMinimum("ingress", ("kr",), ("PERSON",), "block")
    assert await _blocked(replace(POLICY, minimums=(minimum,)), line)
    major = _line("hwpx-studio", "사진과 쪽별")
    assert await _blocked(replace(POLICY, entity_actions=(("MAJOR", "block"),)), major)


@pytest.fixture
def shipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(shipped_skills, "_PACKAGES", tmp_path)
    shipped_skills._lines.cache_clear()
    yield tmp_path
    shipped_skills._lines.cache_clear()


async def test_contacts_and_lone_names_in_a_shipped_file_are_checked(shipped: Path) -> None:
    contact = "표지를 만든 담당자 김민수의 연락처는 010-1234-5678입니다."
    (shipped / "SKILL.md").write_text(f"이름: 김민수\n{contact}\n", encoding="utf-8")
    assert await _blocked(BLOCK, "이름: 김민수")
    assert await _blocked(BLOCK, contact)
    assert "010-1234-5678" not in await inspect_text(POLICY, contact)


async def test_a_chat_that_blocks_personal_data_reads_the_shipped_guides_to_the_end() -> None:
    read = [_step("read_file", s, file_path=f"/{s}/SKILL.md", limit=2000) for s in GUIDES]
    model = _RecordingModel(responses=[*read, AIMessage(content="done")])
    skills: list[dict[str, Any]] = [
        {"name": n, "slug": s, "description": d} for s, (n, d) in STUDIO_LISTINGS.items()
    ]
    graph = _build_agent(
        model,
        [],
        "System" + build_skills_prompt(skills),
        conversation_gate=BLOCK,
        backend=FilesystemBackend(root_dir=PACKAGES, virtual_mode=True),
    )
    state = await graph.ainvoke({"messages": [HumanMessage(id="q", content="go")]}, _config())
    assert state["messages"][-1].content == "done"
    seen = "\n".join(str(message.content) for message in model.seen[-1])
    for skill in GUIDES:
        assert all(line in seen for line in _guide(skill).split("\n"))
