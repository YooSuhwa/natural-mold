"""Build-time adaptation for OpenSandbox 1.1.1, which always uploads its Linux runtime."""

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
