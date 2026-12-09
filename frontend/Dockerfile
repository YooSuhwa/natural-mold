FROM node:26.15.0-alpine AS builder

WORKDIR /app

RUN npm install --global bun@1.4.5

COPY package.json bun.lock bunfig.toml .node-version ./
COPY frontend/package.json ./frontend/package.json
COPY backend/skill-node/package.json ./backend/skill-node/package.json
COPY vendor/ ./vendor/
RUN --mount=type=cache,target=/root/.bun/install/cache \
    BUN_CONFIG_HTTP_IDLE_TIMEOUT=30 bun install --frozen-lockfile --filter frontend

COPY frontend ./frontend
COPY backend/skill-node ./backend/skill-node

# NEXT_PUBLIC_* must be present at build time — Next inlines it into the client
# bundle, so a runtime env var alone won't reach the browser. Compose passes
# this via build args; the default suits local compose on localhost.
ARG NEXT_PUBLIC_API_BASE_URL=http://localhost:8001
ARG NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL
ENV NEXT_PUBLIC_CHAT_RUNTIME=$NEXT_PUBLIC_CHAT_RUNTIME

WORKDIR /app/frontend
RUN bun run build

FROM node:26.15.0-alpine AS runner

WORKDIR /app

COPY --from=builder /app/frontend/.next/standalone ./
COPY --from=builder /app/frontend/.next/static ./frontend/.next/static
COPY --from=builder /app/frontend/public ./frontend/public

EXPOSE 3000

ENV NODE_ENV=production
ENV HOSTNAME="0.0.0.0"
ARG NEXT_PUBLIC_CHAT_RUNTIME=langgraph_v3
ENV NEXT_PUBLIC_CHAT_RUNTIME=$NEXT_PUBLIC_CHAT_RUNTIME

WORKDIR /app/frontend
CMD ["node", "server.js"]
