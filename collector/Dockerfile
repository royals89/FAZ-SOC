# Collector image: one image, two entrypoints (receiver, publisher), run as separate containers.
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Before production: pin the base image by digest (FROM python:3.13-slim@sha256:...) and scan in ECR.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY pyproject.toml ./
COPY soc_collector ./soc_collector
RUN pip install . && rm -rf /root/.cache

# Runs as whatever non-root UID compose assigns (2001 receiver, 2002 publisher); no user is baked in.
USER 65534:65534
ENTRYPOINT ["python", "-m"]
CMD ["soc_collector.receiver"]
