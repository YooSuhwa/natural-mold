ARG DOCUMENT_EDITOR_BUILD=off
FROM node:26.15.1-alpine AS base

WORKDIR /app

RUN npm install --global bun@1.4.5

COPY package.json bun.lock bunfig.toml .node-version ./
COPY packages/room-client/package.json ./packages/room-client/
COPY packages/moldy-character/package.json ./packages/moldy-character/
COPY packages/design-tokens/package.json ./packages/design-tokens/
COPY office/package.json ./office/package.json
COPY frontend/package.json ./frontend/package.json
COPY backend/skill-node/package.json ./backend/skill-node/package.json
COPY vendor/ ./vendor/
RUN --mount=type=cache,target=/root/.bun/install/cache \
    BUN_CONFIG_HTTP_IDLE_TIMEOUT=30 bun install --network-concurrency 8 --frozen-lockfile

COPY packages/room-client/src ./packages/room-client/src
COPY packages/moldy-character/src ./packages/moldy-character/src
COPY packages/design-tokens/tokens.css packages/design-tokens/scoped.css ./packages/design-tokens/
COPY frontend ./frontend
COPY backend/skill-node ./backend/skill-node

FROM base AS editor-off

FROM base AS editor-on
COPY scripts/document-engines/install-*.mjs ./scripts/document-engines/
ARG DOCUMENT_EDITOR_BUNDLE
COPY docker/document-engines/${DOCUMENT_EDITOR_BUNDLE}/*.tgz ./archives/
RUN --network=none set -eu; for name in text word slides chart; do \
      node "scripts/document-engines/install-$name.mjs" archives/moldy-document-"$name"-*.tgz; \
    done
ARG NEXT_PUBLIC_MOLDY_WORD
ARG NEXT_PUBLIC_MOLDY_SLIDES
ARG NEXT_PUBLIC_MOLDY_CHART

FROM editor-${DOCUMENT_EDITOR_BUILD} AS builder
# The public API URL must be present at build time — Next inlines it into the client
# bundle, so a runtime env var alone won't reach the browser. Compose passes
# this via build args; the default suits local compose on localhost.
ARG NEXT_PUBLIC_API_BASE_URL=http://localhost:8001
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
ARG NEXT_PUBLIC_MOLDY_LOGIN_3D=true
ENV NEXT_PUBLIC_MOLDY_LOGIN_3D=$NEXT_PUBLIC_MOLDY_LOGIN_3D
ARG NEXT_PUBLIC_MOLDY_SUPPORT_URL=
ENV NEXT_PUBLIC_MOLDY_SUPPORT_URL=$NEXT_PUBLIC_MOLDY_SUPPORT_URL

WORKDIR /app/frontend
RUN bun run build

FROM node:26.15.1-alpine AS runner

WORKDIR /app

COPY --from=builder /app/frontend/.next/standalone ./
COPY --from=builder /app/frontend/.next/static ./frontend/.next/static
COPY --from=builder /app/frontend/public ./frontend/public

EXPOSE 3000

ENV NODE_ENV=production
ENV HOSTNAME="0.0.0.0"

WORKDIR /app/frontend
CMD ["node", "server.js"]
