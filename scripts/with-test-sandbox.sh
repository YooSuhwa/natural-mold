#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
COMPOSE_PROJECT_NAME="moldy-sandbox-test-$(openssl rand -hex 8)"
SKILL_SANDBOX_API_KEY="$(openssl rand -hex 32)"
export COMPOSE_PROJECT_NAME SKILL_SANDBOX_API_KEY
compose=(docker compose --env-file /dev/null -p "$COMPOSE_PROJECT_NAME"
  -f "$root/docker-compose.yml" -f "$root/docker/opensandbox/test.compose.yml")
cleanup() {
  "${compose[@]}" down --volumes --rmi local
}
trap cleanup EXIT
"${compose[@]}" up -d --build --wait --wait-timeout 300 opensandbox
server=$("${compose[@]}" images -q opensandbox)
docker run --rm --pull never --network none -i --entrypoint python "$server" - \
  < "$root/docker/opensandbox/test-sidecar-ports.py"
SKILL_SANDBOX_DOMAIN=$("${compose[@]}" port opensandbox 8090)
SKILL_SANDBOX_IMAGE=$(docker image inspect "$COMPOSE_PROJECT_NAME-skill:local" --format '{{.Id}}')
export SKILL_SANDBOX_DOMAIN SKILL_SANDBOX_IMAGE
export SKILL_SANDBOX_ENABLED=true SKILL_SANDBOX_USE_SERVER_PROXY=true RUN_GOAL_SANDBOX_TEST=1
"$@"
