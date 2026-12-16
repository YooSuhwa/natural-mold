FROM opensandbox/execd:v1.1.0@sha256:6cf7dba2f21f0b536e100563d841ac58a9f31c2b0a081b7ac76796a24d6f47e2 AS execd

FROM node:26.15.0-slim AS skill-node

WORKDIR /app

RUN npm install --global bun@1.4.5

COPY package.json bun.lock bunfig.toml ./
COPY frontend/package.json ./frontend/package.json
COPY office/package.json ./office/package.json
COPY packages/room-client/package.json ./packages/room-client/package.json
COPY packages/design-tokens/package.json ./packages/design-tokens/package.json
COPY backend/skill-node/package.json ./backend/skill-node/package.json
COPY vendor/ ./vendor/
RUN --mount=type=cache,target=/root/.bun/install/cache \
    BUN_CONFIG_HTTP_IDLE_TIMEOUT=30 bun install --network-concurrency 8 --frozen-lockfile --prod --filter @moldy/skill-node-runtime --ignore-scripts

FROM node:26.15.0-slim AS node-runtime

FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
RUN node --version
COPY --from=skill-node /app/node_modules /app/node_modules
COPY --from=skill-node /app/backend/skill-node /app/backend/skill-node

ENV NODE_PATH=/app/backend/skill-node/node_modules

# Preinstall the exact Linux payload distributed by OpenSandbox server 1.1.1.
# The marker belongs to the final image only after all five copies succeed.
COPY --from=execd /execd /bootstrap.sh /usr/local/bin/bwrap /usr/local/libexec/opensandbox-session-gate /usr/local/libexec/opensandbox-launcher /opt/opensandbox/
LABEL dev.moldy.opensandbox.execd="opensandbox/execd:v1.1.0"
