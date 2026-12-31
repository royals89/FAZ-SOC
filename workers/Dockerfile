# Workers image (detection engine, OpenSearch indexer, AI queue worker, report worker, health worker). Build from the REPOSITORY ROOT:
#   docker build -f workers/Dockerfile -t <registry>/workers:<tag> .
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Before production: pin the base image by digest (FROM python:3.13-slim@sha256:...) and scan in ECR.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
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
RUN pip install ./collector ./backend ./workers ./ai && rm -rf /build /root/.cache

WORKDIR /app
# Rules ship inside the image: a rule change is a reviewed commit and a new image, never an edit on the host.
COPY detection-rules /app/detection-rules
# Every rule's own test cases must pass or the image does not build.
RUN python -m soc_workers.detection.selftest /app/detection-rules

# Runs as the non-root UID compose assigns; no user is baked in.
USER 65534:65534
ENTRYPOINT ["python", "-m"]
CMD ["soc_workers.detection.worker"]
