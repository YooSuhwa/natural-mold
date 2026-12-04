from pathlib import Path

import yaml

from app.conversation_runs.site import RUN_JOBS


def test_compose_run_worker_advertises_the_registered_run_types() -> None:
    compose = Path(__file__).resolve().parents[3] / "docker-compose.yml"
    services = yaml.safe_load(compose.read_text())["services"]
    command = services["run-worker"]["command"]
    advertised = command[command.index("--types") + 1].split(",")
    assert set(advertised) == set(RUN_JOBS)
    assert "--types" not in services["worker"]["command"]
