# AI investigation agent for Amazon Bedrock AgentCore Runtime. Build from the REPOSITORY ROOT:
#   docker buildx build --platform linux/arm64 -f ai/Dockerfile -t <registry>/ai-agent:<tag> .
# AgentCore Runtime runs ARM64 containers and calls POST /invocations and GET /ping on port 8080.
# STATUS: NOT BUILT in the authoring session (no Docker daemon there). NOT DEPLOYED.
# Base image pinned by digest (looked up on Docker Hub 2026-12-31). Refresh the digest when rebuilding; scan in ECR.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
# Third-party packages come only from requirements.lock (exact versions with SHA-256 hashes; regenerate with
# deployment/images/lock-dependencies.sh). The project's own code is then installed without dependency resolution.
COPY ai/requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY collector/pyproject.toml collector/
COPY collector/soc_collector collector/soc_collector
COPY backend/pyproject.toml backend/
COPY backend/soc_backend backend/soc_backend
COPY workers/pyproject.toml workers/
COPY workers/soc_workers workers/soc_workers
COPY ai/pyproject.toml ai/
COPY ai/soc_ai ai/soc_ai
RUN pip install --no-deps --no-build-isolation --no-index ./collector ./backend ./workers "./ai[runtime]" && pip check && rm -rf /build /root/.cache

# See ai/certs/README.md. The build stops here if the bundle has not been provided.
COPY ai/certs/global-bundle.pem /etc/soc/rds/global-bundle.pem
ENV SOC_DB_SSLMODE=verify-full SOC_DB_SSLROOTCERT=/etc/soc/rds/global-bundle.pem

WORKDIR /app
# The image holds no shell tools the agent could be talked into using: it exposes only the nine
# functions in soc_ai.tools. Runs as an unprivileged user.
USER 65534:65534
EXPOSE 8080
CMD ["python", "-m", "soc_ai.runtime_app"]
