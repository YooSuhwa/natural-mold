"""Run the isolated browser suite for a complete local candidate and prepare a review checklist."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

import candidate

ROOT = candidate.ROOT
REQUIRED = (
    "officePrint",
    "requireEngines",
    "hangulImport",
    "hangulPdf",
    "slides",
    "word",
    "sheetCharts",
)
CASES = {
    "generates and previews": ("docx", "xlsx", "pptx", "hwpx"),
    "publishes verified Office files": ("docx", "xlsx", "pptx", "pdf"),
    "concurrent copy requests": ("md", "docx"),
    "saves only the selected worksheet": ("xlsx",),
    "preserves two ordered tables": ("docx", "hwpx"),
    "edits only the selected HWPX cell": ("hwp", "hwpx"),
    "highlights one line": ("pdf", "md"),
    "opens long HTML": ("html",),
    "links a local picture": ("html",),
    "replaces one shared slide picture": ("pptx",),
    "replaces one unshared slide picture": ("pptx",),
    "limits access to uploaded Hangul": ("hwp", "hwpx"),
    "opens the same originals": ("md", "html", "docx", "xlsx", "pptx", "pdf", "hwpx", "hwp"),
    "marks generated artifacts failed": ("docx",),
}


def record(report, results):
    stats = results["stats"]
    checks = report["cleanup"]
    executed = report["executed_ids"]
    if (
        report["status"] != "passed"
        or report["lane"] != "scripted"
        or report["project"] != "scripted-full"
        or report["retries"] != 0
        or report["unexpected_failures"]
        or executed != report["selected_ids"]
        or len(checks) < 10
        or not all(x is True for x in checks.values())
        or any(stats[k] != 0 for k in ("unexpected", "flaky", "skipped"))
        or stats["expected"] != len(executed)
        or not re.fullmatch("[a-f0-9]{64}", report["export_tree_sha256"])
    ):
        raise SystemExit("Incomplete browser run")
    if not all(results["config"]["metadata"].get(key) is True for key in REQUIRED):
        raise SystemExit("Required engine disabled")
    formats = {}
    for prefix, extensions in CASES.items():
        matches = [
            case
            for case in executed
            if case.startswith("scripted-full::e2e/document-artifact-viewers.spec.ts::" + prefix)
        ]
        if len(matches) != 1:
            raise SystemExit(f"Missing or ambiguous scenario: {prefix}")
        for ext in extensions:
            formats.setdefault(ext, {"checks": [], "review": "pending"})["checks"].append(
                matches[0]
            )
    return {
        "run": report["run_id"],
        "export_sha256": report["export_tree_sha256"],
        "formats": formats,
    }


def validated(path):
    raw = path.read_bytes()
    bundle = json.loads(raw)
    if not all(
        bundle.get(key) is True
        for key in ("hangul_import", "hangul_pdf", "sheet_charts", "slide_charts")
    ):
        raise SystemExit("A complete candidate is required")
    if not candidate.printer_pin(bundle) or bundle.get("reader") != candidate.reader_hash():
        raise SystemExit("Reader or printer changed")
    if bundle["web"] != candidate.check_web(True, True, True):
        raise SystemExit("Web package changed")
    candidate.require_images(bundle["office"], bundle["hangul"], bundle["print"])
    return hashlib.sha256(raw).hexdigest(), bundle


def pdf_viewer(root=ROOT):
    frontend = root / "frontend"
    package = frontend / "node_modules/pdfjs-dist"
    version = json.loads((frontend / "package.json").read_text())["dependencies"]["pdfjs-dist"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("An exact PDF.js version is required")
    if version != json.loads((package / "package.json").read_text())["version"]:
        raise SystemExit("Installed PDF.js version changed")
    files = {"pdf.worker.min.mjs": package / "build/pdf.worker.min.mjs"}
    for name in ("cmaps", "standard_fonts", "wasm", "iccs"):
        resources = [p for p in (package / name).rglob("*") if p.is_file()]
        if not resources:
            raise SystemExit(f"Missing PDF.js resources: {name}")
        for source in resources:
            files[source.relative_to(package).as_posix()] = source
    web = frontend / "public/vendor/pdfjs" / version
    hashes = {}
    for name, source in files.items():
        served = web / name
        if (
            served.is_symlink()
            or not served.is_file()
            or served.read_bytes() != source.read_bytes()
        ):
            raise SystemExit(f"Unexpected PDF asset: {name}")
        hashes[name] = hashlib.sha256(source.read_bytes()).hexdigest()
    return {
        "version": version,
        "lock": hashlib.sha256((root / "bun.lock").read_bytes()).hexdigest(),
        "assets": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        "module": hashlib.sha256((package / "build/pdf.mjs").read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    path = folder / "candidate.json"
    digest, bundle = validated(path)
    viewer = pdf_viewer()
    env = {k: v for k, v in os.environ.items() if not k.startswith("E2E_DOCUMENT_")}
    env.update(
        E2E_DOCUMENT_ENGINE_IMAGE=bundle["office"],
        E2E_DOCUMENT_HANGUL_IMAGE=bundle["hangul"],
        E2E_DOCUMENT_PRINT_IMAGE=bundle["print"],
        E2E_DOCUMENT_WORD="enabled",
        E2E_DOCUMENT_SLIDES="enabled",
        E2E_DOCUMENT_SHEET_CHARTS="enabled",
        E2E_DOCUMENT_HANGUL_PDF="enabled",
    )
    run = uuid.uuid4().hex
    manifest = Path(".omo/evidence/project-restart-consolidated-roadmap") / f"document-{run}.json"
    subprocess.run(
        [
            "bash",
            "scripts/run-isolated-e2e-tests.sh",
            "scripted",
            "--project",
            "scripted-full",
            "--manifest",
            str(manifest),
            "--",
            "e2e/document-artifact-viewers.spec.ts",
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )
    report = json.loads((ROOT / manifest).read_text())
    results = json.loads(
        (Path(report["export_directory_absolute"]) / "results/execution.json").read_text()
    )
    receipt = record(report, results)
    if validated(path)[0] != digest or viewer != pdf_viewer():
        raise SystemExit("Candidate changed during the browser run")
    directory = folder / "reviews" / digest
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{run}.json"
    payload = {
        **receipt,
        "candidate_sha256": digest,
        "bundle": bundle,
        "pdf_viewer": viewer,
        "manifest": str(manifest),
    }
    candidate.write(target, (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode())
    print(f"Pending format review: {target}")


if __name__ == "__main__":
    main()
