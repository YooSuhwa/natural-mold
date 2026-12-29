FROM node:26.15.1-slim AS skill-node

WORKDIR /app

RUN npm install --global bun@1.4.5

COPY package.json bun.lock bunfig.toml ./
COPY frontend/package.json ./frontend/package.json
COPY office/package.json ./office/package.json
COPY packages/room-client/package.json ./packages/room-client/package.json
COPY packages/moldy-character/package.json ./packages/moldy-character/package.json
COPY packages/design-tokens/package.json ./packages/design-tokens/package.json
COPY backend/skill-node/package.json backend/skill-node/read-sheet.cjs ./backend/skill-node/
COPY vendor/ ./vendor/
RUN --mount=type=cache,target=/root/.bun/install/cache \
    BUN_CONFIG_HTTP_IDLE_TIMEOUT=30 bun install --network-concurrency 8 --frozen-lockfile --prod --filter @moldy/skill-node-runtime --ignore-scripts

FROM node:26.15.1-slim AS node-runtime

FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 libseccomp2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
RUN node --version
COPY --from=skill-node /app/node_modules ./node_modules
COPY --from=skill-node /app/backend/skill-node ./backend/skill-node

ENV SKILL_NODE_BINARY=/usr/local/bin/node
ENV SKILL_NODE_MODULES_DIR=/app/backend/skill-node/node_modules

COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/README.md ./README.md
COPY backend/vendor/skillevaluator-1.5.0/ vendor/skillevaluator-1.5.0/
RUN uv sync --frozen --no-dev

COPY backend/app/ app/
COPY backend/scripts/benchmark_goal_sandbox.py backend/scripts/ensure_app_role.py scripts/
COPY backend/alembic/ alembic/
COPY backend/alembic.ini .

EXPOSE 8000

CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
