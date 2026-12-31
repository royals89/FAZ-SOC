# Workers image (detection engine, OpenSearch indexer, AI queue worker, report worker, health worker). Build from the REPOSITORY ROOT:
#   docker build -f workers/Dockerfile -t <registry>/workers:<tag> .
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Base image pinned by digest (looked up on Docker Hub 2026-12-31). Refresh the digest when rebuilding; scan in ECR.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
# Third-party packages come only from requirements.lock (exact versions with SHA-256 hashes; regenerate with
# deployment/images/lock-dependencies.sh). The project's own code is then installed without dependency resolution.
COPY workers/requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY collector/pyproject.toml collector/
COPY collector/soc_collector collector/soc_collector
COPY backend/pyproject.toml backend/
COPY backend/soc_backend backend/soc_backend
COPY workers/pyproject.toml workers/
COPY workers/soc_workers workers/soc_workers
# soc_ai is installed WITHOUT its "runtime" extra: the queue worker only passes requests to the agent
# runtime and stores results. The agent framework is not in this image.
COPY ai/pyproject.toml ai/
COPY ai/soc_ai ai/soc_ai
RUN pip install --no-deps --no-build-isolation --no-index ./collector ./backend ./workers ./ai && pip check && rm -rf /build /root/.cache

WORKDIR /app
# Rules ship inside the image: a rule change is a reviewed commit and a new image, never an edit on the host.
COPY detection-rules /app/detection-rules
# Every rule's own test cases must pass or the image does not build.
RUN python -m soc_workers.detection.selftest /app/detection-rules

# Runs as the non-root UID compose assigns; no user is baked in.
USER 65534:65534
ENTRYPOINT ["python", "-m"]
CMD ["soc_workers.detection.worker"]
