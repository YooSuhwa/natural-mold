"""Run only the shipped generators and their immutable inputs in the pinned container."""

import asyncio
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from app.marketplace.skill_execution_profiles import manifest
from app.skills.execution.execution_plans import Target, command_tokens, require

from . import isolated

_GENERATORS = {
    "markdown-document": ("python", "scripts/generate.py", "md"),
    "docx-document": ("node", "scripts/create_docx.cjs", "docx"),
    "xlsx-spreadsheet": ("node", "scripts/create_xlsx.cjs", "xlsx"),
    "pptx-presentation": ("node", "scripts/create_pptx.cjs", "pptx"),
    "patent-hwpx-generator": ("python", "scripts/generate_hwpx.py", "hwpx"),
}
_PACKAGE_ROOT = Path(__file__).resolve().parents[3] / "seed/system_skill_packages"
_REPORT = ("node", "scripts/create_langgraph_v3_artifacts.cjs", "--prefix", "moldy-langgraph-v3")


async def resolve(slug: str, command: str, tree: dict[str, bytes]) -> tuple[str, ...] | None:
    generator = _GENERATORS.get(slug)
    if not generator or len(command) > 8192:
        return None
    cmd = command_tokens(command)
    if not (slug == "docx-document" and cmd == _REPORT):
        if cmd[:2] != generator[:2]:
            return None
        require(
            len(cmd) == 6
            and cmd[2] == "--input"
            and cmd[4] == "--output"
            and re.fullmatch(r"examples/[\w-]+(?:\.[\w-]+)?\.json", cmd[3])
            and cmd[3] in tree
            and re.fullmatch(r"[\w][\w ()-]{0,100}\." + generator[2], cmd[5]),
            "command_invalid",
        )
    require(tree == await asyncio.to_thread(manifest, _PACKAGE_ROOT / slug), "tree_changed")
    return cmd


def outputs(cmd: tuple[str, ...]) -> tuple[str, ...]:
    if cmd == _REPORT:
        return ("moldy-langgraph-v3-report.md", "moldy-langgraph-v3-notes.txt")
    return (cmd[5],)


_LAUNCH = """
import os,stat,subprocess,sys
from pathlib import Path
out=Path('/tmp/out')
out.mkdir()
n=int(sys.argv[1])
names=sys.argv[2:2+n]
env=dict(os.environ, OUTPUTS_DIR=str(out), PYTHONDONTWRITEBYTECODE='1')
subprocess.run(sys.argv[2+n:], env=env, check=True, stdout=subprocess.DEVNULL)
if {p.name for p in out.iterdir()} - {'.moldy-work'} != set(names):
    sys.exit(1)
for name in names:
    p=out / name
    if not stat.S_ISREG(p.lstat().st_mode):
        sys.exit(1)
    data=p.open('rb').read(1048577)
    sys.stdout.buffer.write(len(data).to_bytes(4,'big') + data)
"""


async def run(target: Target, root: Path) -> str:
    from app.skills.execution.skill_dispatch import recheck

    names = outputs(target.argv)
    with TemporaryDirectory() as folder:
        if not target.files:
            raise ValueError("Missing document generator")
        await asyncio.to_thread(isolated.stage, Path(folder) / "package", target.files)
        await asyncio.to_thread(Path(folder).chmod, 0o755)
        await recheck()
        data = await isolated.container(
            target.evidence["runner"][2],
            Path(folder),
            [str(len(names)), *names, *target.argv],
            launcher=_LAUNCH,
        )
    await recheck()
    for name in names:
        size = int.from_bytes(data[:4], "big")
        require(0 < size <= len(data) - 4)
        with (root / name).open("xb") as stream:
            stream.write(data[4 : 4 + size])
        data = data[4 + size :]
    require(not data)
    return ", ".join(names)
