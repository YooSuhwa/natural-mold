FROM node:22-alpine AS builder
WORKDIR /app
RUN corepack enable pnpm
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY packages/room-client/package.json ./packages/room-client/
COPY packages/design-tokens/package.json ./packages/design-tokens/
COPY office/package.json ./office/
COPY frontend/package.json ./frontend/
COPY backend/skill-node/package.json ./backend/skill-node/
COPY vendor/ ./vendor/
RUN pnpm install --frozen-lockfile --filter @moldy/office...
COPY packages/room-client/src ./packages/room-client/src
COPY packages/design-tokens/tokens.css ./packages/design-tokens/
COPY office/index.html office/tsconfig.json office/vite.config.ts ./office/
COPY office/public ./office/public
COPY office/src ./office/src
RUN pnpm --dir office build && test -s office/dist/fonts/Jua-Regular.woff2

FROM nginx:stable-alpine
ENV MOLDY_LISTEN=8080 MOLDY_API_UPSTREAM=backend:8000 MOLDY_WEB_UPSTREAM=frontend:3000
COPY office/gateway/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=builder /app/office/dist /usr/share/nginx/html/office
EXPOSE 8080
