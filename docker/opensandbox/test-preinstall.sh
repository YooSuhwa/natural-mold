#!/bin/sh
# Usage: sh docker/opensandbox/test-preinstall.sh SKILL_IMAGE SERVER_IMAGE
set -eu
skill=${1:?Pass the local skill image}
server=${2:?Pass the local OpenSandbox server image}

# Compare the installed files with the upstream image without exposing a socket.
manifest() {
    docker run --rm --pull never --network none --entrypoint sh "$1" -ec '
        shift
        for file do
            stat -c "%a %u %g" "$file"
            sha256sum "$file" | cut -d" " -f1
        done
    ' sh "$@"
}
upstream=$(manifest opensandbox/execd:v1.1.0 /execd /bootstrap.sh /usr/local/bin/bwrap \
    /usr/local/libexec/opensandbox-session-gate /usr/local/libexec/opensandbox-launcher)
installed=$(manifest "$skill" /opt/opensandbox/execd /opt/opensandbox/bootstrap.sh \
    /opt/opensandbox/bwrap /opt/opensandbox/opensandbox-session-gate \
    /opt/opensandbox/opensandbox-launcher)
test "$installed" = "$upstream"
test "$(docker image inspect -f '{{index .Config.Labels "dev.moldy.opensandbox.execd"}}' "$skill")" \
    = opensandbox/execd:v1.1.0

# Verify dispatch inside the built server, including a misleading request tag.
docker run --rm --pull never --network none -i --entrypoint python "$server" - <<'PY'
import os
from types import SimpleNamespace
from unittest.mock import Mock

from opensandbox_server.services.docker.runtime import DockerRuntimeMixin

for expected, actual, calls in [("", "", 5), ("pinned", "other", 5), ("pinned", "pinned", 0)]:
    os.environ["MOLDY_PREINSTALLED_IMAGE_ID"] = expected
    container = SimpleNamespace(attrs={"Image": actual, "Config": {"Image": "pinned"}})
    service = Mock(spec=DockerRuntimeMixin)
    DockerRuntimeMixin._prepare_sandbox_runtime(service, container, "test")
    assert len(service.method_calls) == calls, service.method_calls
print("PASS runtime files, image identity and fallback")
PY
