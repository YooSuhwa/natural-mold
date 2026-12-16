#!/bin/sh
# Usage: sh docker/opensandbox/test-capacity.sh SERVER_IMAGE
set -eu
server=${1:?Pass the local OpenSandbox server image}
docker run --rm --pull never --network none -i --entrypoint python "$server" - <<'PY'
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from fastapi import HTTPException
from opensandbox_server.services.docker import docker_service as docker
from opensandbox_server.services.docker.docker_service import DockerSandboxService
from opensandbox_server.services.docker.moldy_capacity import limit_creation, reserve

@contextmanager
def denied():
    try:
        yield
    except HTTPException as exc:
        assert exc.status_code == 429 and exc.detail["code"] == "MOLDY_CAPACITY"
    else:
        raise AssertionError("unexpected admission")

root = Path("/var/lib/opensandbox")
root.mkdir(parents=True, exist_ok=True)
started, release = Event(), Event()

def provision():
    with reserve("first", 1, set):
        started.set()
        assert release.wait(5)
        raise OSError("provisioning failed")

with ThreadPoolExecutor(max_workers=1) as executor:
    pending = executor.submit(provision)
    assert started.wait(5)
    try:
        with denied(), reserve("other", 1, set):
            pass
        # Once visible via Docker, a pending create still counts only once.
        with reserve("second", 2, lambda: {"first"}):
            with denied(), reserve("third", 2, set):
                pass
    finally:
        release.set()
    assert isinstance(pending.exception(), OSError)

stale = root / "moldy-pending" / "crashed.pending"
stale.touch()
with reserve("after-error", 1, set):
    assert not stale.exists()

os.environ.update(MOLDY_SANDBOX_LIMIT="2", MOLDY_SANDBOX_PROJECT="local")
service = Mock()
listing = service.docker_client.api.containers
listing.return_value = [
    {"Labels": {"id": "old"}},
    {"Labels": {"id": "foreign", "moldy_project": "other"}},
]
request = Mock()
request.metadata = {"app": "moldy", "standby": "true", "moldy_project": "other"}
provision = Mock()
guard = limit_creation("id")(provision)
with denied():
    guard(service, "reserve", request)
provision.assert_not_called()
del request.metadata["standby"]
guard(service, "foreground", request)
assert request.model_copy.call_args.kwargs["update"]["metadata"]["moldy_project"] == "local"
listing.assert_called_with(all=True, filters={"label": ["id", "app=moldy"]}, trunc=False)
listing.return_value.append({"Labels": {"id": "occupied", "moldy_project": "local"}})
with denied():
    guard(service, "full", request)
os.environ["MOLDY_SANDBOX_LIMIT"] = "0"
guard(service, "unlimited", request)
assert provision.call_count == 2
assert hasattr(DockerSandboxService._provision_sandbox, "__wrapped__")
config = Mock()
config.runtime.type = "docker"
config.docker.api_timeout = 30
with patch.object(docker.docker, "from_env") as client, patch.object(docker, "SecureRuntimeResolver"):
    inventory = client.return_value.containers.list
    inventory.return_value = []
    first = DockerSandboxService(config)
    expiry = datetime.now(timezone.utc) + timedelta(minutes=30)
    first._metadata_store.set_expiration("claimed", expiry)
    assert (root / "metadata/_expiration/claimed.json").exists()
    def entry(id_, project):
        labels = {
            docker.SANDBOX_ID_LABEL: id_,
            docker.SANDBOX_EXPIRES_AT_LABEL: (expiry - timedelta(hours=1)).isoformat(),
            "moldy_project": project,
        }
        return Mock(attrs={"Config": {"Labels": labels}})
    inventory.return_value = [entry("claimed", "local"), entry("other", "foreign")]
    with patch.object(DockerSandboxService, "_schedule_expiration") as schedule, patch.object(
        DockerSandboxService, "_expire_sandbox"
    ) as expire:
        DockerSandboxService(config)
        schedule.assert_called_once_with("claimed", expiry)
        expire.assert_not_called()
print("PASS renewed expiry after recreation and foreign timer isolation")
print("PASS concurrency, failed and crashed creates, project scope, foreground priority, OFF")
PY
