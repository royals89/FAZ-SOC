# Web interface image: build the static bundle, serve it with an unprivileged nginx.
#   docker build -f frontend/Dockerfile -t <registry>/frontend:<tag> frontend
# STATUS: NOT BUILT in the authoring session (no Docker daemon there). `npm ci && npm run build` and the
# nginx configuration were run there directly.
# Before production: pin both base images by digest (FROM ...@sha256:...) and scan in ECR.
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts ./
COPY public ./public
COPY src ./src
RUN npm run build

FROM nginxinc/nginx-unprivileged:stable-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
# Runs as the non-root UID compose assigns (2008 soc-web). Listens on 8080, reachable only from the reverse proxy.
USER 65534:65534
EXPOSE 8080
