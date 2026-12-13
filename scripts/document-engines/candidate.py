"""Qualify a local development bundle. No registry writes, deployment or live DB access."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
RHWP = "c196cb8ad98b2b7b05918c064f171f5f5fe8cac9ca25cbca9896fda3c45c77d1"


def check_web():
    pin = json.loads((FRONTEND / "src/lib/api/text-engine.json").read_text())
    for asset, expected in (
        ("vendor/rhwp/rhwp_bg.wasm", RHWP),
        (f"document-engines/{pin['build']}/text.js", pin["script"]),
    ):
        source = FRONTEND / "public" / asset
        if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Unexpected asset: {asset}")
    return {"text": pin, "rhwp": RHWP, "protocol": 1}


def qualify(office, hangul, previous_office):
    if not all(re.fullmatch("sha256:[a-f0-9]{64}", v) for v in (office, hangul, previous_office)):
        raise SystemExit("Local immutable image IDs required")
    env = dict(
        os.environ,
        MOLDY_DISABLE_ENV_FILE="true",
        PYTHON_DOTENV_DISABLED="1",
        TEST_DOCUMENT_ENGINE_IMAGE=office,
        TEST_HANGUL_IMAGE=hangul,
        TEST_PREVIOUS_OFFICE_IMAGE=previous_office,
    )
    subprocess.run(
        [
            str(ROOT / "backend/.venv/bin/python"),
            "-m",
            "pytest",
            "-q",
            "-x",
            "--tb=short",
            "tests/test_office_generation.py",
            "tests/test_office_pictures.py",
            "tests/test_document_generation.py",
            "tests/test_document_engine_lifecycle.py",
            "tests/test_hangul_generation.py",
            "tests/test_pdf_fields.py",
            "tests/test_conversions.py",
            "tests/test_document_conversion_tools.py",
            "tests/test_document_working_copy.py",
            "tests/authz/test_new_route_contract.py",
        ],
        env=env,
        cwd=ROOT / "backend",
        check=True,
    )


def write(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    current = args.directory / "candidate.json"
    previous = args.directory / "previous.json"
    old = current.read_bytes() if current.exists() else None
    web = check_web()
    if args.rollback:
        candidate = json.loads(previous.read_text())
        if candidate["web"] != web:
            raise SystemExit("Install the matching pinned web package before rollback")
    else:
        candidate = {
            "office": os.environ["DOCUMENT_ENGINE_IMAGE"],
            "hangul": os.environ["DOCUMENT_HANGUL_IMAGE"],
            "web": web,
        }
    previous_office = json.loads(old)["office"] if old else candidate["office"]
    qualify(candidate["office"], candidate["hangul"], previous_office)
    if check_web() != web:
        raise SystemExit("Web package changed during validation")
    payload = (json.dumps(candidate, indent=2, sort_keys=True) + "\n").encode()
    if old != payload:
        if old:
            write(previous, old)
        write(current, payload)
    print(f"Qualified local candidate: {current}")


if __name__ == "__main__":
    main()
