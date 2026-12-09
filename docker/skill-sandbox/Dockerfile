# The image every skill sandbox starts from (SKILL_SANDBOX_IMAGE,
# docs/design-docs/skill-sandbox-docker.md). Same runtimes as the backend image so
# a skill behaves the same in the sandbox: Python 3.12, Node 26.15.0 and the
# skill-node packages (docx, pptxgenjs, xlsx), plus curl and git.
FROM node:26.15.0-slim AS skill-node

WORKDIR /app

RUN npm install --global bun@1.4.5

COPY package.json bun.lock bunfig.toml ./
COPY backend/skill-node/package.json ./backend/skill-node/package.json
COPY vendor/ ./vendor/
RUN bun install --frozen-lockfile --prod --filter @moldy/skill-node-runtime --ignore-scripts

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
