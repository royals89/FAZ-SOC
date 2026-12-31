# Backend API image. Build from the REPOSITORY ROOT (migrations live in database/):
#   docker build -f backend/Dockerfile -t <registry>/backend:<tag> .
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Before production: pin the base image by digest (FROM python:3.13-slim@sha256:...) and scan in ECR.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app/backend
COPY backend/pyproject.toml ./
COPY backend/soc_backend ./soc_backend
RUN pip install . && rm -rf /root/.cache
# Migrations run from this image as a one-shot job (compose profile "migrate").
COPY database /app/database

# Runs as the non-root UID compose assigns (2004 soc-api); no user is baked in.
USER 65534:65534
EXPOSE 8000
CMD ["uvicorn", "--factory", "soc_backend.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--timeout-graceful-shutdown", "20"]
