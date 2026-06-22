# syntax=docker/dockerfile:1.7
# ─── deps: install npm deps (also used as dev target via override) ───────────
FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
# Drop the lockfile before install: it is generated on macOS (arm64) and omits
# the linux-musl rollup binary (@rollup/rollup-linux-x64-musl), so `npm run build`
# fails on this Alpine image (npm optional-deps bug npm/cli#4828). Removing it lets
# npm resolve the platform-correct optional deps for the build host.
RUN rm -f package-lock.json && npm install --no-audit --no-fund

# ─── build: production bundle ────────────────────────────────────────────────
FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# ─── prod: nginx serving static + reverse-proxy /api → backend ───────────────
FROM nginx:1.27-alpine AS prod
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
