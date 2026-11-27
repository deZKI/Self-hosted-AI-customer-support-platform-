# ---- этап сборки -------------------------------------------------------------
FROM node:20-alpine AS builder

WORKDIR /app

ENV NODE_OPTIONS=--max-old-space-size=1024

COPY package*.json ./
# `--legacy-peer-deps` обязателен: arborist npm 10 падает на peer-графе
# этого проекта ("Cannot read properties of null (reading 'edgesOut')").
RUN npm ci --prefer-offline --no-audit --legacy-peer-deps

COPY tsconfig.json vite.config.ts index.html ./
COPY src ./src
COPY public ./public
# Генератор theme-copy запускается из `prebuild` — скрипты тоже нужны в образе.
COPY scripts ./scripts

RUN npm run build

# ---- runtime (только статика, без Node) --------------------------------------
FROM nginxinc/nginx-unprivileged:stable-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 3000

# Entrypoint образа запускает nginx от непривилегированного пользователя.
CMD ["nginx", "-g", "daemon off;"]
