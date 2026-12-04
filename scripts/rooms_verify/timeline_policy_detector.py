"""A private, pinned Korean detector for the Rooms policy acceptance scenario."""

from __future__ import annotations

import os
import re
import runpy
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx

SOURCE = Path(__file__).resolve().parents[2] / "docker/pii-detector"
MODEL = "schift-io/schift-ko-pii-v7@9d9bc145"


def _docker(*args: str) -> str:
    engine = shutil.which("docker")
    if not engine:
        raise RuntimeError("Docker is required for the private Schift sidecar")
    return subprocess.check_output([engine, *args], text=True, timeout=40).strip()  # noqa: S603 -- argv only


def _ready(url: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                health = client.get(url + "/healthz")
                if health.status_code == 200 and health.json() == {"model": MODEL}:
                    return
            except httpx.RequestError:
                pass
            time.sleep(0.25)
    raise RuntimeError("The pinned local Schift detector did not become ready")


@contextmanager
def detector_sidecar() -> Iterator[str]:
    """Hash the six pinned files before launching a new loopback-only sidecar."""
    directory = os.environ.get("ROOMS_S14_MODEL_DIR")
    if not directory:
        raise ValueError("Set ROOMS_S14_MODEL_DIR to the downloaded schift-ko-pii-v7 directory")
    directory = str(Path(directory).resolve(strict=True))
    manifest = runpy.run_path(str(SOURCE / "model_files.py"))
    if manifest["mismatched"](Path(directory)):
        raise ValueError("ROOMS_S14_MODEL_DIR does not match the pinned Schift revision")
    # Load the exact server source of the frozen product revision with the prepared image's deps.
    name = "moldy-rooms-s14-" + uuid4().hex
    model_mount = f"type=bind,src={directory},dst=/models/schift-ko-pii-v7,readonly"
    source_mount = f"type=bind,src={SOURCE},dst=/opt/pii-detector,readonly"
    container = _docker(
        "run",
        "--detach",
        "--name",
        name,
        "--pull=never",
        "--publish",
        "127.0.0.1::8095",
        "--mount",
        model_mount,
        "--mount",
        source_mount,
        "moldy-pii-detector:local",
    )
    try:
        endpoint = _docker("port", container, "8095/tcp")
        if not re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", endpoint):
            raise ValueError("Docker did not publish the isolated detector on one loopback port")
        url = f"http://{endpoint}"
        _ready(url, 110)
        if _owned.get(url) is not None:
            raise RuntimeError("Duplicate detector endpoint in one acceptance process")
        _owned[url] = container
        try:
            yield url
        finally:
            del _owned[url]
    finally:
        _docker("rm", "--force", container)


_owned: dict[str, str] = {}


@contextmanager
def detector_outage(url: str) -> Iterator[None]:
    """Suspend only this acceptance process's container, preserving the pinned origin."""
    container = _owned[url]
    _docker("pause", container)
    try:
        yield
    finally:
        _docker("unpause", container)
        _ready(url, 10)


def detect_email(url: str) -> None:
    value = "검수용 주소는 fixture.s14@example.invalid입니다."
    with httpx.Client(timeout=6, trust_env=False) as client:
        response = client.post(
            url + "/detect",
            json={"texts": [value]},
            headers={"X-Moldy-Required-Detector": MODEL},
        )
        response.raise_for_status()
        data = response.json()
    if data["model"] != MODEL or not any(
        entity["entity"] == "EMAIL" and "fixture.s14@" in value[entity["start"] : entity["end"]]
        for entity in data["results"][0]
    ):
        raise AssertionError("The local model did not detect the synthetic email span")
