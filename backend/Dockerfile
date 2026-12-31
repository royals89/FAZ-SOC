# Backend API image. Build from the REPOSITORY ROOT (migrations live in database/):
#   docker build -f backend/Dockerfile -t <registry>/backend:<tag> .
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Base image pinned by digest (looked up on Docker Hub 2026-12-31). Refresh the digest when rebuilding; scan in ECR.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app/backend
# Third-party packages come only from requirements.lock (exact versions with SHA-256 hashes; regenerate with
# deployment/images/lock-dependencies.sh). The project's own code is then installed without dependency resolution.
COPY backend/requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY backend/pyproject.toml ./
COPY backend/soc_backend ./soc_backend
RUN pip install --no-deps --no-build-isolation --no-index . && pip check && rm -rf /root/.cache
# Migrations run from this image as a one-shot job (compose profile "migrate").
COPY database /app/database

# Runs as the non-root UID compose assigns (2004 soc-api); no user is baked in.
USER 65534:65534
EXPOSE 8000
CMD ["uvicorn", "--factory", "soc_backend.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--timeout-graceful-shutdown", "20"]
