# Reverse proxy image: TLS termination, security headers, request limits.
#   docker build -t <registry>/reverse-proxy:<tag> reverse-proxy
# STATUS: NOT BUILT in the authoring session (no Docker daemon there). The configuration was run there
# with nginx 1.24 against the real API (see docs/milestone-7/Milestone_7_Report.md).
# Base image pinned by digest (looked up on Docker Hub 2026-12-31). Refresh when rebuilding; scan in ECR.
FROM nginxinc/nginx-unprivileged:stable-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY api_proxy.inc /etc/nginx/conf.d/api_proxy.inc
# Runs as the non-root UID compose assigns (2009 soc-proxy). The certificate and key are mounted read-only.
USER 65534:65534
EXPOSE 8443
