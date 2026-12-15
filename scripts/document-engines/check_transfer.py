"""Compare downloaded OCI layouts and an unextracted web tar with a trusted local candidate."""

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path


def regular(root, *parts):
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Unexpected link: {path}")
    if not path.is_file():
        raise ValueError(f"Expected file: {path}")
    return path


def image(root, pin):
    if root.is_symlink():
        raise ValueError("Unexpected layout link")
    layout = json.loads(regular(root, "oci-layout").read_bytes())
    if layout["imageLayoutVersion"] != "1.0.0":
        raise ValueError("Unsupported OCI layout")
    entries = json.loads(regular(root, "index.json").read_bytes())["manifests"]
    if len(entries) != 1 or entries[0]["digest"] != pin:
        raise ValueError(f"Unexpected image identity: {root.name}")
    seen = set()

    def visit(item):
        digest = item["digest"]
        if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
            raise ValueError("Invalid OCI digest")
        path = regular(root, "blobs", "sha256", digest[7:])
        if path.stat().st_size != item["size"]:
            raise ValueError("Unexpected OCI object size")
        kind = item["mediaType"]
        if (digest, kind) in seen:
            return
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest[7:]:
                raise ValueError(f"Unexpected object digest: {digest}")
        seen.add((digest, kind))
        if kind in (
            "application/vnd.oci.image.index.v1+json",
            "application/vnd.docker.distribution.manifest.list.v2+json",
        ):
            children = json.loads(path.read_bytes())["manifests"]
            if not children:
                raise ValueError("Empty OCI index")
            for child in children:
                visit(child)
        elif kind in (
            "application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json",
        ):
            manifest = json.loads(path.read_bytes())
            visit(manifest["config"])
            for layer in manifest["layers"]:
                visit(layer)
        elif item is entries[0]:
            raise ValueError("Expected an OCI index or manifest")

    visit(entries[0])
    return len(seen)


def packages(path, raw, web):
    expected = {
        f"moldy-document-{web[key]['build']}.tgz": web[key]["archive"]
        for key in ("text", "word", "slides", "chart")
        if key in web
    }
    expected["candidate.json"] = hashlib.sha256(raw).hexdigest()
    count = len(expected) - 1
    with tarfile.open(path, "r:") as archive:
        for member in archive:
            if not member.isfile() or member.name not in expected:
                raise ValueError(f"Unexpected web archive entry: {member.name}")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError(f"Unreadable web archive entry: {member.name}")
            digest = hashlib.sha256()
            with stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != expected.pop(member.name):
                raise ValueError(f"Changed web archive entry: {member.name}")
    if expected or not count:
        raise ValueError("Incomplete web archive")
    return count


def verify(candidate, directory):
    raw = candidate.read_bytes()
    bundle = json.loads(raw)
    web = packages(regular(directory, "web.tar"), raw, bundle["web"])
    names = ["office", "hangul"]
    if "print" in bundle:
        names.append("print")
    results = {name: image(directory / name, bundle[name]) for name in names}
    if candidate.read_bytes() != raw:
        raise ValueError("Candidate changed during verification")
    return {**results, "web": web}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.candidate, args.directory)))
    except (ValueError, TypeError, KeyError, OSError, tarfile.TarError) as exc:
        raise SystemExit(f"Transfer verification failed: {exc}") from exc


if __name__ == "__main__":
    main()
