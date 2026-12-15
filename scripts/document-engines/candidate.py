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


def check_web(slides=False, word=False, chart=False):
    pin = json.loads((FRONTEND / "src/lib/api/text-engine.json").read_text())
    assets = [
        ("vendor/rhwp/rhwp_bg.wasm", RHWP),
        (f"document-engines/{pin['build']}/text.js", pin["script"]),
    ]
    web = {"text": pin, "rhwp": RHWP, "protocol": 1}
    for key, active in (("slides", slides), ("word", word), ("chart", chart)):
        if active:
            viewer = json.loads((FRONTEND / f"src/lib/api/{key}-engine.json").read_text())
            assets.append((f"document-engines/{viewer['build']}/{key}.js", viewer["script"]))
            web[key] = viewer
    for asset, expected in assets:
        source = FRONTEND / "public" / asset
        if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Unexpected asset: {asset}")
    return web


def require_images(*pins):
    for pin in set(pins):
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", pin):
            raise SystemExit("Local immutable image IDs required")
        inspected = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", pin],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if inspected.returncode or inspected.stdout.strip() != pin:
            raise SystemExit(f"Local engine unavailable: {pin}")


def qualify(
    office,
    hangul,
    previous_office,
    previous_hangul,
    hangul_import,
    hangul_pdf,
    sheet_charts,
    printer=None,
):
    if not all(
        re.fullmatch("sha256:[a-f0-9]{64}", v)
        for v in (office, hangul, previous_office, previous_hangul)
    ):
        raise SystemExit("Local immutable image IDs required")
    env = dict(
        os.environ,
        MOLDY_DISABLE_ENV_FILE="true",
        PYTHON_DOTENV_DISABLED="1",
        TEST_DOCUMENT_ENGINE_IMAGE=office,
        TEST_HANGUL_IMAGE=hangul,
        TEST_PREVIOUS_OFFICE_IMAGE=previous_office,
        TEST_PREVIOUS_HANGUL_IMAGE=previous_hangul,
        TEST_HANGUL_IMPORT="enabled" if hangul_import else "disabled",
        TEST_SHEET_CHARTS="enabled" if sheet_charts else "disabled",
        TEST_HANGUL_PDF="enabled" if hangul_pdf else "disabled",
    )
    env.pop("DOCUMENT_PRINT_IMAGE", None)
    env.pop("TEST_DOCUMENT_PRINT_IMAGE", None)
    if printer:
        env["TEST_DOCUMENT_PRINT_IMAGE"] = printer
        reader = ROOT / "backend/document-worker"
        subprocess.run(
            [str(reader / ".venv/bin/python"), "-m", "unittest", "test_engine.WorkerTests"],
            env=env,
            cwd=reader,
            check=True,
            timeout=180,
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
            "tests/test_sheet_chart_edits.py",
            "tests/test_office_pictures.py",
            "tests/test_document_generation.py",
            "tests/test_document_engine_lifecycle.py",
            "tests/test_hangul_generation.py",
            "tests/test_pdf_fields.py",
            "tests/test_conversions.py",
            "tests/test_document_csv_sheets.py",
            "tests/test_document_conversion_tools.py",
            "tests/test_document_working_copy.py",
            "tests/authz/test_new_route_contract.py",
            *(["tests/test_printed_documents.py"] if printer else []),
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


def reader_hash():
    folder = ROOT / "backend/document-worker"
    digests = {}
    for name in (
        "engine.mjs",
        "figures.mjs",
        "parse.py",
        "serve.py",
        "package-lock.json",
        "ocr.sha256",
    ):
        digests[name] = hashlib.sha256((folder / name).read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()


def printer_pin(candidate):
    if "print" not in candidate:
        return None
    pin = candidate["print"]
    if not isinstance(pin, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin):
        raise SystemExit("Immutable local print image ID required")
    return pin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--with-hangul-pdf", action="store_true")
    parser.add_argument("--with-word", action="store_true")
    parser.add_argument("--with-slides", action="store_true")
    parser.add_argument("--with-sheet-charts", action="store_true")
    parser.add_argument("--with-slide-charts", action="store_true")
    parser.add_argument("--with-office-pdf", action="store_true")
    args = parser.parse_args()
    if args.with_slide_charts and not args.with_slides:
        parser.error("Slide charts require --with-slides")
    if (
        args.with_word or args.with_slides or args.with_sheet_charts or args.with_office_pdf
    ) and args.rollback:
        parser.error("Rollback derives features from the previous candidate")
    args.directory.mkdir(parents=True, exist_ok=True)
    current = args.directory / "candidate.json"
    previous = args.directory / "previous.json"
    old = current.read_bytes() if current.exists() else None
    if args.rollback:
        candidate = json.loads(previous.read_text())
        if candidate.get("slide_charts") is True and "slides" not in candidate["web"]:
            raise SystemExit("Cannot restore slide charts without the slides viewer")
        web = check_web(
            "slides" in candidate["web"],
            "word" in candidate["web"],
            "chart" in candidate["web"],
        )
        if candidate["web"] != web:
            raise SystemExit("Install the matching pinned web package before rollback")
    else:
        web = check_web(args.with_slides, args.with_word, args.with_sheet_charts)
        candidate = {
            "office": os.environ["DOCUMENT_ENGINE_IMAGE"],
            "hangul": os.environ["DOCUMENT_HANGUL_IMAGE"],
            "web": web,
            "hangul_import": True,
            "hangul_pdf": args.with_hangul_pdf,
            "sheet_charts": args.with_sheet_charts,
            "slide_charts": args.with_slide_charts,
        }
        if args.with_office_pdf:
            candidate["print"] = os.environ.get("DOCUMENT_PRINT_IMAGE")
            candidate["reader"] = reader_hash()
    printer = printer_pin(candidate)
    if args.rollback and printer and candidate.get("reader") != reader_hash():
        raise SystemExit("Install the matching document reader before rollback")
    prior = json.loads(old) if old else candidate
    pins = [candidate["office"], candidate["hangul"]]
    if printer:
        pins.append(printer)
    if not args.rollback:
        pins.extend([prior["office"], prior["hangul"]])
        if prior_pin := printer_pin(prior):
            pins.append(prior_pin)
    require_images(*pins)
    qualify(
        candidate["office"],
        candidate["hangul"],
        prior["office"],
        prior["hangul"],
        candidate.get("hangul_import") is True,
        candidate.get("hangul_pdf") is True,
        candidate.get("sheet_charts") is True,
        printer,
    )
    require_images(*pins)
    if printer and candidate.get("reader") != reader_hash():
        raise SystemExit("Document reader changed during validation")
    if check_web("slides" in web, "word" in web, "chart" in web) != web:
        raise SystemExit("Web package changed during validation")
    payload = (json.dumps(candidate, indent=2, sort_keys=True) + "\n").encode()
    if old != payload:
        if old:
            write(previous, old)
        write(current, payload)
    print(f"Qualified local candidate: {current}")


if __name__ == "__main__":
    main()
