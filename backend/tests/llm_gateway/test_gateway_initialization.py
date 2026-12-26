"""Exercise the Compose initializer in an empty directory, without starting a service."""

from pathlib import Path
from subprocess import DEVNULL, run
from sys import executable
from tempfile import TemporaryDirectory

import yaml

COMPOSE = Path(__file__).resolve().parents[3] / "docker-compose.yml"


def test_gateway_initialization_preserves_existing_settings_and_restores_missing_ones() -> None:
    service = yaml.safe_load(COMPOSE.read_text())["services"]["init-secrets"]
    (command,) = service["command"]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        worker = root / "moldy" / "secrets.env"
        database = root / "moldy-db" / "password"
        gateway = root / "llm-gateway" / "authz-secret"
        worker.parent.mkdir()
        database.parent.mkdir()
        gateway.parent.mkdir()
        script = command.replace("/run/", "")

        def initialize() -> tuple[dict[str, str], str]:
            run([executable, "-I", "-c", script], cwd=root, env={}, stdout=DEVNULL, check=True)
            values = dict(line.split("=", 1) for line in worker.read_text().splitlines())
            signing = values["LLM_AUTHZ_TOKEN_SECRET"]
            peer = gateway.read_text()
            assert len(signing.encode()) >= 32 and len(peer.encode()) >= 32
            assert signing not in (values["JWT_SECRET"], values["MCP_RUNTIME_TOKEN_SECRET"])
            assert peer not in values.values()
            return values, peer

        original, peer = initialize()
        password = database.read_text()
        assert initialize() == (original, peer) and database.read_text() == password
        worker.write_text("UNRELATED=preserved\n")
        recovered, existing_peer = initialize()
        assert recovered["UNRELATED"] == "preserved" and existing_peer == peer
        gateway.unlink()
        preserved, _ = initialize()
        assert preserved == recovered
