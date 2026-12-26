"""Prepare the network, then run the OpenSandbox server (docs/design-docs/skill-sandbox-docker.md).

1. Join Docker's default bridge, where the server starts sandboxes: it proxies the
   backend's execd calls to their addresses there, and Compose cannot attach a
   service to that network. The Docker socket the server needs already allows it.
2. Fill ``publish_host`` / ``host_ip`` in sandbox.toml. Sandbox ports are published
   on the Docker host and this server, being in a container, reaches them there:
   on Docker Desktop through host.docker.internal to 127.0.0.1, on Linux at the
   bridge gateway. Neither is reachable from outside the host. Override with
   OPENSANDBOX_PUBLISH_HOST and OPENSANDBOX_HOST_IP.
3. Use the completed Compose builds by image ID. Standalone servers keep
   the configured egress image. Resolve dependencies before serving requests.
"""

import os
import socket
import tomllib
from hashlib import sha256
from pathlib import Path

import docker
from docker.errors import ImageNotFound

TEMPLATE = Path("/etc/opensandbox/sandbox.toml")
CONFIG = Path("/var/lib/opensandbox/sandbox.toml")

client = docker.from_env()
container = client.containers.get(socket.gethostname())
pin = Path("/run/moldy-sandbox/image-id")
project = container.labels.get("com.docker.compose.project")


def built_image(service: str) -> str | None:
    """Resolve only this Compose project's completed build, never a global tag."""
    if not project:
        return None
    builders = client.containers.list(
        all=True,
        filters={
            "label": [
                f"com.docker.compose.project={project}",
                f"com.docker.compose.service={service}",
            ]
        },
    )
    if len(builders) != 1:
        return None
    state = builders[0].attrs["State"]
    if state["Status"] != "exited" or state["ExitCode"] != 0:
        return None
    return builders[0].attrs["Image"]


skill_image = None
if pin.parent.is_dir():
    pin.unlink(missing_ok=True)
    if skill_image := built_image("skill-sandbox-image"):
        pin.write_text(skill_image, encoding="ascii")

os.environ.pop("MOLDY_SANDBOX_PROJECT", None)
if project:
    local = (
        bool(skill_image)
        and os.getenv("APP_ENV", "dev") == "dev"
        and os.getenv("INSTALL_PROFILE", "minimal") == "minimal"
        and os.getenv("STORAGE_BACKEND", "local") == "local"
        and os.getenv("ARTIFACT_STORAGE_BACKEND", "local") == "local"
        and not os.getenv("GOAL_SANDBOX_EVIDENCE_PATH")
    )
    raw = os.getenv("MOLDY_COMPOSE_SANDBOX_LIMIT") or os.getenv("SKILL_SANDBOX_MAX_COUNT")
    limit = int(raw or (8 if local else 0))
    if limit < 0:
        raise ValueError("SKILL_SANDBOX_MAX_COUNT must be non-negative")
    if pin.parent.is_dir():
        pin.with_name("default-limit").write_text(str(limit), encoding="ascii")
    os.environ["MOLDY_SANDBOX_LIMIT"] = str(limit)
    os.environ["MOLDY_SANDBOX_PROJECT"] = sha256(project.encode()).hexdigest()[:32]

if "bridge" not in container.attrs["NetworkSettings"]["Networks"]:
    client.networks.get("bridge").connect(container)

if client.info().get("OperatingSystem") == "Docker Desktop":
    publish_host, host_ip = "127.0.0.1", "host.docker.internal"
else:
    gateway = client.networks.get("bridge").attrs["IPAM"]["Config"][0]["Gateway"]
    publish_host = host_ip = gateway
publish_host = os.environ.get("OPENSANDBOX_PUBLISH_HOST") or publish_host
host_ip = os.environ.get("OPENSANDBOX_HOST_IP") or host_ip

template = TEMPLATE.read_text()
default_egress = 'image = "opensandbox/egress:v1.1.7"'
if default_egress in template and (egress_image := built_image("sandbox-egress-image")):
    template = template.replace(default_egress, f'image = "{egress_image}"')
config = tomllib.loads(template)
os.environ.pop("MOLDY_PREINSTALLED_IMAGE_ID", None)
execd = config["runtime"]["execd_image"]
if (
    skill_image
    and client.images.get(skill_image).labels.get("dev.moldy.opensandbox.execd") == execd
):
    os.environ["MOLDY_PREINSTALLED_IMAGE_ID"] = skill_image

for image in (execd, config["egress"]["image"]):
    try:
        client.images.get(image)
    except ImageNotFound:
        if image.startswith("sha256:"):
            raise
        print(f"opensandbox: pulling {image}", flush=True)
        client.images.pull(image)

os.environ.pop("MOLDY_EVALUATION_IMAGE", None)
os.environ.pop("MOLDY_EVALUATION_ENGINES", None)
if (
    skill_image
    and config["egress"]["mode"] == "dns+nft"
    and config["storage"]["allowed_host_paths"] == []
    and config["docker"]["no_new_privileges"]
):
    engines = client.images.get(skill_image).labels.get("dev.moldy.skill.engines", "")
    os.environ["MOLDY_EVALUATION_IMAGE"] = sha256(skill_image.encode()).hexdigest()
    os.environ["MOLDY_EVALUATION_ENGINES"] = engines

CONFIG.write_text(template.replace("@PUBLISH_HOST@", publish_host).replace("@HOST_IP@", host_ip))
os.environ["SANDBOX_CONFIG_PATH"] = str(CONFIG)
print(f"opensandbox: sandbox ports on {publish_host}, reached at {host_ip}", flush=True)
os.execvp("opensandbox-server", ["opensandbox-server"])
