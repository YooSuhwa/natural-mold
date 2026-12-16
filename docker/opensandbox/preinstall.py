"""Version-checked runtime installation and admission hooks for OpenSandbox 1.1.1."""

from hashlib import sha256
from pathlib import Path
from sysconfig import get_path

runtime = Path(get_path("purelib")) / "opensandbox_server/services/docker/runtime.py"
source = runtime.read_bytes()
if sha256(source).hexdigest() != "84222fb1e69257ec433469efa0c5da8eaad220e9ed971e907677cbff2ae499be":
    raise RuntimeError("Review OpenSandbox runtime distribution before upgrading the server")

# Use Docker's actual immutable image ID, never a request label or mutable tag.
# Keep the complete upstream distribution path for every other container.
anchor = "        self._copy_execd_to_container(container, sandbox_id, platform)"
guard = """        import os

        installed = os.environ.get("MOLDY_PREINSTALLED_IMAGE_ID")
        if installed and container.attrs.get("Image") == installed:
            logger.info("sandbox=%s | using preinstalled execd", sandbox_id)
            return
"""
text = source.decode()
if text.count(anchor) != 1:
    raise RuntimeError("Expected one OpenSandbox Linux runtime installation site")
runtime.write_text(text.replace(anchor, guard + anchor), encoding="utf-8")

# The Docker worker thread continues even after its HTTP caller disconnects.
# Admission must cover the actual provision, including concurrent creates.
service = runtime.with_name("docker_service.py")
source = service.read_bytes()
if sha256(source).hexdigest() != "b688b393a1ca24b63b6ffbcaf125cafb4445ef720d10f5264da08db0d3a0a451":
    raise RuntimeError("Review OpenSandbox Docker admission before upgrading the server")
runtime.with_name("moldy_capacity.py").write_bytes(
    Path(__file__).with_name("capacity.py").read_bytes()
)
runtime.with_name("moldy_monitor.py").write_bytes(
    Path(__file__).with_name("monitor.py").read_bytes()
)
# Docker labels keep the original (short) standby expiry. Persist the provider's
# renewal overrides in the same named volume as its SQLite store. Another
# project's server cannot read these overrides and must not run our timers.
text = source.decode()
for anchor, replacement in (
    (
        "import os\n",
        (
            "import os\nfrom pathlib import Path\nfrom .moldy_capacity import limit_creation\n"
            "from .moldy_monitor import start_monitor\n"
        ),
    ),
    (
        "        self._restore_existing_sandboxes()",
        "        self._restore_existing_sandboxes()\n        start_monitor(SANDBOX_ID_LABEL)",
    ),
    (
        "self._metadata_store = DockerMetadataStore()",
        'self._metadata_store = DockerMetadataStore(Path("/var/lib/opensandbox/metadata"))',
    ),
    (
        "            sidecar_for = labels.get(EGRESS_SIDECAR_LABEL)",
        """            project = labels.get("moldy_project")
            if project and project != os.getenv("MOLDY_SANDBOX_PROJECT"):
                continue
            sidecar_for = labels.get(EGRESS_SIDECAR_LABEL)""",
    ),
    (
        "    def _provision_sandbox(",
        "    @limit_creation(SANDBOX_ID_LABEL)\n    def _provision_sandbox(",
    ),
):
    if text.count(anchor) != 1:
        raise RuntimeError(f"Expected one OpenSandbox Docker patch site: {anchor}")
    text = text.replace(anchor, replacement)
service.write_text(text, encoding="utf-8")
