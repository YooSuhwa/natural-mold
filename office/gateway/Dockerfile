FROM node:26.15.1-alpine AS builder
WORKDIR /app
RUN npm install --global bun@1.4.5
COPY package.json bun.lock bunfig.toml ./
COPY packages/room-client/package.json ./packages/room-client/
COPY packages/moldy-character/package.json ./packages/moldy-character/
COPY packages/design-tokens/package.json ./packages/design-tokens/
COPY office/package.json ./office/
COPY frontend/package.json ./frontend/
COPY backend/skill-node/package.json ./backend/skill-node/
COPY vendor/ ./vendor/
RUN --mount=type=cache,target=/root/.bun/install/cache \
    BUN_CONFIG_HTTP_IDLE_TIMEOUT=30 bun install --network-concurrency 8 --frozen-lockfile
COPY packages/room-client/src ./packages/room-client/src
COPY packages/moldy-character/src ./packages/moldy-character/src
COPY packages/design-tokens/tokens.css ./packages/design-tokens/
COPY office/index.html office/tsconfig.json office/vite.config.ts ./office/
COPY office/public ./office/public
COPY office/src ./office/src
RUN bun run --cwd office build && test -s office/dist/fonts/Jua-Regular.woff2

FROM nginx:stable-alpine
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
ENV MOLDY_LISTEN=8080 MOLDY_API_UPSTREAM=backend:8000 MOLDY_WEB_UPSTREAM=frontend:3000
COPY office/gateway/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=builder /app/office/dist /usr/share/nginx/html/office
EXPOSE 8080
