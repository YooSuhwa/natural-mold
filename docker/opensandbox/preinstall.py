"""Version-checked runtime installation and admission hooks for OpenSandbox 1.1.1."""

from hashlib import sha256
from pathlib import Path
from sysconfig import get_path

runtime = Path(get_path("purelib")) / "opensandbox_server/services/docker/runtime.py"
source = runtime.read_bytes()
if sha256(source).hexdigest() != "84222fb1e69257ec433469efa0c5da8eaad220e9ed971e907677cbff2ae499be":
    raise RuntimeError("Review OpenSandbox runtime distribution before upgrading the server")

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
        "        image_uri = image_tags[0] if image_tags else container.image.short_id",
        """        image_uri = image_tags[0] if image_tags else container.image.short_id
        if labels.get("app") == "moldy" and labels.get("kind") == "skill_evaluation_agent":
            image_uri = container.attrs["Image"]""",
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

main = Path(get_path("purelib")) / "opensandbox_server/main.py"
source = main.read_bytes()
if sha256(source).hexdigest() != "346b220c700aa68c4823682731c2679ad01e59bc82c3c8cb0392de164d16e2dc":
    raise RuntimeError("Review OpenSandbox readiness before upgrading the server")
anchor = '    return {"status": "healthy"}'
health = """    import os
    status = {"status": "healthy"}
    if image := os.getenv("MOLDY_EVALUATION_IMAGE"):
        status["evaluation"] = {
            "image_fingerprint": image,
            "engines": os.environ["MOLDY_EVALUATION_ENGINES"].split(","),
        }
    return status"""
text = source.decode()
if text.count(anchor) != 1:
    raise RuntimeError("Expected one OpenSandbox health check")
main.write_text(text.replace(anchor, health), encoding="utf-8")
