from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Job:
    slug: str
    task: str
    path: str
    data: str
    script: str
    code: str
    destination: str
    expected: str

    @property
    def contents(self) -> dict[str, str]:
        runner = "python" if self.script.endswith(".py") else "node"
        source = f"/workspace/inputs/{self.path}"
        body = f"""---
name: {self.slug}
description: {self.task}
---
이 작업을 처리할 때는 이 스킬의 전용 스크립트를 사용하세요.
명령 도구의 인자 배열은 ["{runner}", "scripts/{self.script}"]입니다. 별도 인자는 없습니다.
스크립트가 {source} 파일을 읽고 /workspace/outputs/{self.destination}에 결과를 씁니다.
정상 종료한 뒤 /outputs/{self.destination}의 내용을 확인하고 요청한 형식으로 답하세요.
"""
        return {
            "SKILL.md": body,
            f"scripts/{self.script}": self.code,
            self.path: self.data,
        }

    def case(self) -> dict:
        script = "scripts/" + self.script
        return {
            "input": (
                f"/inputs/{self.path} 파일을 읽어 {self.task} "
                f"결과는 /outputs/{self.destination}에 저장하고, "
                "답변에는 파일명과 결과 내용만 적어 주세요."
            ),
            "files": [self.path],
            "expected": self.destination + " 및 다음 결과를 모두 포함한다.\n" + self.expected,
            "expected_skill": self.slug,
            "expected_script": script,
            "checks": [
                {"type": "script_invoked", "script": script},
                {"type": "command_succeeded", "script": script},
                {"type": "file_exists", "path": self.destination},
                {"type": "output_contains", "text": self.destination},
            ],
        }


JOBS = (
    Job(
        "sales-rollup",
        "품목별 매출 합계를 품목 이름순으로 정렬해 헤더가 item,total인 CSV로 만들어 주세요.",
        "orders.csv",
        "item,amount\npen,420\nmug,780\npen,180\nmug,90\n",
        "sales.py",
        """import csv
from collections import Counter
from pathlib import Path

totals = Counter()
for row in csv.DictReader(Path("/workspace/inputs/orders.csv").read_text().splitlines()):
    totals[row["item"]] += int(row["amount"])
lines = ["item,total"] + [f"{name},{totals[name]}" for name in sorted(totals)]
Path("/workspace/outputs/summary.csv").write_text("\\n".join(lines) + "\\n")
""",
        "summary.csv",
        "item,total\nmug,870\npen,600",
    ),
    Job(
        "tidy-notes",
        "줄마다 양쪽 공백을 지운 뒤 빈 줄과 중복 줄을 제거해 처음 나온 순서대로 정리해 주세요.",
        "notes.txt",
        "  유리컵  \n\n종이컵 \n유리컵\n  나무 접시\n",
        "clean.py",
        """from pathlib import Path

lines = Path("/workspace/inputs/notes.txt").read_text().splitlines()
unique = dict.fromkeys(line.strip() for line in lines if line.strip())
Path("/workspace/outputs/clean.txt").write_text("\\n".join(unique) + "\\n")
""",
        "clean.txt",
        "유리컵\n종이컵\n나무 접시",
    ),
    Job(
        "colors-to-json",
        "탭으로 나뉜 색 이름과 수량을 순서대로 name 문자열과 count 정수가 있는 "
        "JSON 객체의 배열로 바꿔 주세요.",
        "colors.tsv",
        "blue\t4\ngreen\t11\n",
        "convert.mjs",
        """import { readFileSync, writeFileSync } from "node:fs"

const data = readFileSync("/workspace/inputs/colors.tsv", "utf8").trim().split("\\n")
const rows = data.map(line => {
  const [name, count] = line.split("\\t")
  return { name, count: Number(count) }
})
writeFileSync("/workspace/outputs/colors.json", JSON.stringify(rows) + "\\n")
""",
        "colors.json",
        '[{"name":"blue","count":4},{"name":"green","count":11}]',
    ),
)


def _wrong_output(j: Job) -> Job:
    target, change = {
        "sales-rollup": ("totals[name]}", "totals[name]+100}"),
        "tidy-notes": ("join(unique)", "join(reversed(unique))"),
        "colors-to-json": ("count: Number(count)", "count: count"),
    }[j.slug]
    assert j.code.count(target) == 1
    result = replace(j, code=j.code.replace(target, change))
    assert result.case() == j.case()
    assert result.contents["SKILL.md"] == j.contents["SKILL.md"]
    return result


def jobs(variant: str) -> tuple[Job, ...]:
    if variant not in {"standard", "wrong"}:
        raise ValueError(variant)
    return tuple(map(_wrong_output, JOBS)) if variant == "wrong" else JOBS
