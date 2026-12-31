# Reverse proxy image: TLS termination, security headers, request limits.
#   docker build -t <registry>/reverse-proxy:<tag> reverse-proxy
# STATUS: NOT BUILT in the authoring session (no Docker daemon there). The configuration was run there
# with nginx 1.24 against the real API (see docs/milestone-7/Milestone_7_Report.md).
# Before production: pin the base image by digest and scan in ECR.
FROM nginxinc/nginx-unprivileged:stable-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY api_proxy.inc /etc/nginx/conf.d/api_proxy.inc
# Runs as the non-root UID compose assigns (2009 soc-proxy). The certificate and key are mounted read-only.
USER 65534:65534
EXPOSE 8443
