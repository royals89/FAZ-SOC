# Web interface image: build the static bundle, serve it with an unprivileged nginx.
#   docker build -f frontend/Dockerfile -t <registry>/frontend:<tag> frontend
# STATUS: NOT BUILT in the authoring session (no Docker daemon there). `npm ci && npm run build` and the
# nginx configuration were run there directly.
# Both base images pinned by digest (looked up on Docker Hub 2026-12-31). Refresh when rebuilding; scan in ECR.
FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts ./
COPY public ./public
COPY src ./src
RUN npm run build

FROM nginxinc/nginx-unprivileged:stable-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
# Runs as the non-root UID compose assigns (2008 soc-web). Listens on 8080, reachable only from the reverse proxy.
USER 65534:65534
EXPOSE 8080
