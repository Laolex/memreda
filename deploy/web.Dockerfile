# Static frontend behind Caddy (automatic HTTPS). Build context: repository root.
FROM node:22-bookworm-slim AS build
RUN corepack enable && corepack prepare pnpm@12.16.1 --activate
WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm exec vite build

FROM caddy:2.10-alpine
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/frontend/dist /srv
