#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

image="$(sed -n 's/^FROM \(cr\.agentgateway[^ ]*\)$/\1/p' docker/llm-gateway/Dockerfile)"
container="$(docker create "$image")"
docker cp "$container:/app/agentgateway" "$RUNNER_TEMP/agentgateway"
docker rm "$container"
"$RUNNER_TEMP/agentgateway" --version | python3 -c '
import json, re, sys
version = json.load(sys.stdin)["version"]
if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version) or tuple(map(int, version.split("."))) < (1, 8, 1):
    sys.exit(f"Expected agentgateway >= 1.8.1, got {version}")'
echo "AGENTGATEWAY_BIN=$RUNNER_TEMP/agentgateway" >> "$GITHUB_ENV"
