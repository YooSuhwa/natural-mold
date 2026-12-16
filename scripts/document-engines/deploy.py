"""Prepare, install and select verified document engine bundles for Docker Compose."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path

import candidate
from check_transfer import packages

ROOT = candidate.ROOT
STORE = ROOT / "docker/document-engines"
ENGINES = ("office", "hangul", "print")
WEB = ("text", "word", "slides", "chart")


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_bundle(raw):
    bundle = json.loads(raw)
    if bundle.get("reader") != candidate.reader_hash():
        raise ValueError("Use the matching document reader")
    if not all(
        bundle.get(key) is True
        for key in ("hangul_import", "hangul_pdf", "sheet_charts", "slide_charts")
    ):
        raise ValueError("Expected a complete editor bundle")
    if not all(re.fullmatch("sha256:[a-f0-9]{64}", bundle[key]) for key in ENGINES):
        raise ValueError("Expected immutable engine IDs")
    web = bundle["web"]
    if web["rhwp"] != candidate.RHWP or web["protocol"] != 1:
        raise ValueError("Incompatible editor protocol or Hangul module")
    for name in WEB:
        expected = ROOT / "frontend/src/lib/api" / f"{name}-engine.json"
        if json.loads(expected.read_bytes()) != web[name]:
            raise ValueError(f"Use matching editor sources: {name}")
    return bundle


def pack(source, output):
    raw = (source / "candidate.json").read_bytes()
    bundle = read_bundle(raw)
    images = [bundle[k] for k in ENGINES]
    candidate.require_images(*images)
    output.mkdir(mode=0o700)
    web = output / "web.tar"
    with tarfile.open(web, "w") as archive:
        archive.add(source / "candidate.json", arcname="candidate.json", recursive=False)
        for name in WEB:
            filename = f"moldy-document-{bundle['web'][name]['build']}.tgz"
            archive.add(source / filename, arcname=filename, recursive=False)
    packages(web, raw, bundle["web"])
    subprocess.run(["docker", "image", "save", "-o", output / "images.tar", *images], check=True)
    manifest = {n: checksum(output / n) for n in ("web.tar", "images.tar")}
    manifest["candidate"] = bundle
    output_file = output / "bundle.json"
    candidate.write(output_file, json.dumps(manifest, sort_keys=True).encode())
    print(checksum(output_file))


def pointer():
    path = STORE / "selection.json"
    return json.loads(path.read_bytes()) if path.exists() else {}


def selected(key):
    if not key or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("No matching installation")
    directory = STORE / key
    if directory.is_symlink() or (directory / "candidate.json").is_symlink():
        raise ValueError("Expected a local installation")
    raw = (directory / "candidate.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != key:
        raise ValueError("Candidate changed")
    bundle = read_bundle(raw)
    for name in WEB:
        pin = bundle["web"][name]
        archive = directory / f"moldy-document-{pin['build']}.tgz"
        if archive.is_symlink() or checksum(archive) != pin["archive"]:
            raise ValueError("Installed package changed")
    candidate.require_images(*(bundle[k] for k in ENGINES))
    return bundle


def select(key):
    selected(key)
    current = pointer().get("current")
    if current != key:
        candidate.write(
            STORE / "selection.json", json.dumps({"current": key, "previous": current}).encode()
        )
    print(f"Selected document bundle {key}")


def install(source, digest):
    manifest = (source / "bundle.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != digest:
        raise ValueError("Unexpected bundle manifest")
    info = json.loads(manifest)
    for filename in ("web.tar", "images.tar"):
        if checksum(source / filename) != info[filename]:
            raise ValueError(f"Damaged archive: {filename}")
    raw = (json.dumps(info["candidate"], sort_keys=True, indent=2) + "\n").encode()
    bundle = read_bundle(raw)
    packages(source / "web.tar", raw, bundle["web"])
    key = hashlib.sha256(raw).hexdigest()
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STORE) as temp:
        stage = Path(temp)
        with tarfile.open(source / "web.tar", "r:") as archive:
            for member in archive:
                stream = archive.extractfile(member)
                if not member.isfile() or not stream or Path(member.name).name != member.name:
                    raise ValueError("Unexpected archive entry")
                with stream:
                    (stage / member.name).write_bytes(stream.read())
        subprocess.run(["docker", "image", "load", "-i", source / "images.tar"], check=True)
        destination = STORE / key
        if destination.exists() or destination.is_symlink():
            try:
                selected(key)
            except (OSError, ValueError):
                saved = STORE / f"damaged-{uuid.uuid4().hex}"
                destination.rename(saved)
                try:
                    stage.rename(destination)
                except OSError:
                    saved.rename(destination)
                    raise
        else:
            stage.rename(destination)
    select(key)


def compose(args, *, auto=False):
    env = os.environ.copy()
    command = ["docker", "compose", "-f", "docker-compose.yml"]
    build = env.get("DOCUMENT_EDITOR_BUILD", "auto")
    if build not in {"on", "off", "auto"}:
        raise ValueError("DOCUMENT_EDITOR_BUILD must be auto, on or off")
    bundle = None
    if build != "off":
        try:
            key = pointer().get("current", "")
            bundle = selected(key)
        except (
            AttributeError,
            TypeError,
            KeyError,
            ValueError,
            OSError,
            SystemExit,
            subprocess.TimeoutExpired,
        ) as error:
            if not auto or build == "on":
                raise
            print(
                f"Document editor unavailable ({error}). Using built-in previews.", file=sys.stderr
            )
    if bundle:
        env.update(
            MOLDY_DOC_BUNDLE=key,
            MOLDY_DOC_BRIDGE=checksum(Path(__file__).with_name("serve.py")),
            DOCUMENT_EDITOR_BUILD="on",
        )
        env.update({f"MOLDY_DOC_{k.upper()}": bundle[k] for k in ENGINES})
        command.extend(["-f", "docker-compose.documents.yml", "-f", "docker-compose.editor.yml"])
    else:
        env["DOCUMENT_EDITOR_BUILD"] = "off"
    if auto and (ROOT / "docker-compose.override.yml").is_file():
        command.extend(["-f", "docker-compose.override.yml"])
    if bundle:
        return subprocess.run(command + args, cwd=ROOT, env=env).returncode
    overrides = {"DOCUMENT_EDITOR_BUILD": "off"}
    for name in (
        "DOCUMENT_READ_V2",
        "DOCUMENT_RANGE_TOOLS",
        "ARTIFACT_REVISIONS",
        "DOCUMENT_OCR_ENABLED",
        "DOCUMENT_PARSE_FORMATS",
    ):
        if name in env:
            overrides[name] = env[name]
    services = {name: {"environment": overrides} for name in ("backend", "worker", "run-worker")}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as overlay:
        json.dump({"services": services}, overlay)
        overlay.flush()
        return subprocess.run(command + ["-f", overlay.name] + args, cwd=ROOT, env=env).returncode


def main():
    if sys.argv[1:2] in (["auto"], ["compose"]):
        return compose(sys.argv[2:], auto=sys.argv[1] == "auto")
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Use auto [compose args] for automatic selection or compose [args] to require a verified bundle.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    export = commands.add_parser("pack")
    export.add_argument("source", type=Path)
    export.add_argument("output", type=Path)
    prepare = commands.add_parser("install")
    prepare.add_argument("source", type=Path)
    prepare.add_argument("--sha256", required=True)
    commands.add_parser("rollback")
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.source, args.output)
    elif args.action == "install":
        install(args.source, args.sha256)
    else:
        select(pointer().get("previous"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        KeyError,
        ValueError,
        OSError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        raise SystemExit(f"Document bundle operation failed: {error}") from error
