"""Run the standard verify-moldy skill with isolated conversation workers and evidence."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = Path("output/e2e-captures/20261202-conversation-gate-phase2")


def replace_once(path: Path, before: str, after: str) -> None:
    original = path.read_text()
    if original.count(before) != 1:
        raise SystemExit(f"Incompatible verify-moldy entry in {path.name}: {before!r}")
    path.write_text(original.replace(before, after))


def write_manifest(root: Path, candidates: Iterable[Path], destination: Path) -> None:
    manifest = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(candidates)
        if p.is_file()
    }
    destination.write_text(json.dumps(manifest, indent=2) + "\n")


def capture_frontend(run: str, scripts: Path) -> None:
    snapshot = ROOT / "frontend/.next-verify" / run / "app"
    files = [p for tree in ("src", "messages") for p in (snapshot / tree).rglob("*")]
    write_manifest(snapshot, files, scripts.parent / "frontend-source.json")


def prepare(run: str, skill: Path, local: bool) -> Path:
    scripts = ROOT / ARTIFACTS / "harness" / run / "scripts"
    if scripts.parent.exists():
        raise SystemExit(f"Run {run} already exists. Use a new run ID.")
    shutil.copytree(skill / "scripts", scripts)
    shutil.copytree(skill / "journeys", scripts.parent / "journeys")
    source = scripts.parent / "backend" / "app"
    shutil.copytree(
        ROOT / "backend/app",
        source,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    write_manifest(source, source.rglob("*"), scripts.parent / "backend-source.json")
    relative = (ARTIFACTS / "run-state").as_posix()
    replace_once(
        scripts / "lib.sh",
        'VERIFY_ROOT="$VERIFY_REPO/.verify-moldy"',
        f'VERIFY_ROOT="$VERIFY_REPO/{relative}"',
    )
    # Every command takes a run ID; independent launches need no shared current link.
    replace_once(scripts / "up.sh", 'ln -sfn "runs/$RUN_ID" "$VERIFY_ROOT/current"', ":")
    drive = scripts / "drive.mjs"
    drive.write_text(drive.read_text().replace("'.verify-moldy'", repr(relative)))
    execution = "api" if local else "worker"
    pre_migration = f"""
BACKEND_ENV+=("PYTHONPATH=$VERIFY_SKILL_DIR/backend" "CHAT_RUN_EXECUTION={execution}"
  "DATA_ROOT=$RUN_DIR/data" "AGENT_IMAGE_DIR=$RUN_DIR/data/agents"
  "USER_AVATAR_DIR=$RUN_DIR/data/users"
  CONVERSATION_GATE_WEB_ENABLED=true JOBS_POLL_SECONDS=0.2)
state_set "$RUN_DIR" PG_DATABASE moldy
state_set "$RUN_DIR" PG_USER moldy
state_set "$RUN_DIR" PG_PASSWORD "$PG_PASSWORD"
"""
    replace_once(scripts / "up.sh", "# 2) Migrations", pre_migration + "\n# 2) Migrations")
    replace_once(
        scripts / "up.sh",
        '--app-dir "$VERIFY_REPO/backend"',
        '--app-dir "$VERIFY_SKILL_DIR/backend"',
    )
    if not local:
        start = """
set -m
for index in 1 2; do
  (cd "$RUN_DIR/data" && exec "${BACKEND_ENV[@]}" "$VERIFY_REPO/backend/.venv/bin/python" \\
    -m app.jobs.worker --types conversation.run,conversation.run@v2) \\
    >"$RUN_DIR/logs/worker-$index.log" 2>&1 &
  state_set "$RUN_DIR" "WORKER_PGID_$index" "$!"
done
set +m
"""
        replace_once(scripts / "up.sh", "# 4) Next", start + "\n# 4) Next")
        replace_once(
            scripts / "down.sh",
            'stop_group "${FRONTEND_PGID:-}" frontend',
            'stop_group "${WORKER_PGID_1:-}" worker-1 || exit 1\n'
            'stop_group "${WORKER_PGID_2:-}" worker-2 || exit 1\n'
            'stop_group "${FRONTEND_PGID:-}" frontend',
        )
    return scripts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "drive", "down", "doctor"))
    parser.add_argument("run")
    parser.add_argument("journey", nargs="?")
    parser.add_argument(
        "--skill",
        type=Path,
        default=os.environ.get("VERIFY_MOLDY_SKILL_DIR", ROOT / ".agents/skills/verify-moldy"),
    )
    parser.add_argument("--local", action="store_true", help="Test the API-local execution path")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,40}", args.run):
        parser.error("Run ID must be alphanumeric and may include hyphens")
    scripts = ROOT / ARTIFACTS / "harness" / args.run / "scripts"
    env = {**os.environ, "VERIFY_RUN_ID": args.run}
    if args.action == "up":
        if not (args.skill / "scripts/up.sh").is_file():
            parser.error("Supply the verify-moldy skill directory with --skill")
        scripts = prepare(args.run, args.skill, args.local)
        cmd = ["bash", str(scripts / "up.sh")]
    elif args.action == "drive":
        if not args.journey:
            parser.error("drive needs a journey module or built-in name")
        cmd = ["node", str(scripts / "drive.mjs"), args.journey, "--run", args.run]
    else:
        cmd = ["bash", str(scripts / (args.action + ".sh")), args.run]
    # The requested local skill and journey are executable fixtures, passed as argv.
    process = subprocess.run(cmd, cwd=ROOT, env=env, check=False)  # noqa: S603
    if args.action == "up" and process.returncode == 0:
        capture_frontend(args.run, scripts)
    if args.action == "down" and process.returncode == 0:
        state = ROOT / ARTIFACTS / "run-state/runs" / args.run / "state.env"
        state.write_text(
            "".join(
                line
                for line in state.read_text().splitlines(keepends=True)
                if not line.startswith(("USER_PASSWORD=", "PG_PASSWORD="))
            )
        )
        shutil.rmtree(scripts.parent / "backend", ignore_errors=True)
    raise SystemExit(process.returncode)


if __name__ == "__main__":
    main()
