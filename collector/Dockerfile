# Collector image: one image, two entrypoints (receiver, publisher), run as separate containers.
# STATUS: NOT BUILT in the authoring session (no Docker daemon there).
# Base image pinned by digest (looked up on Docker Hub 2026-12-31). Refresh the digest when rebuilding; scan in ECR.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
# Third-party packages come only from requirements.lock (exact versions with SHA-256 hashes; regenerate with
# deployment/images/lock-dependencies.sh). The project's own code is then installed without dependency resolution.
COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY pyproject.toml ./
COPY soc_collector ./soc_collector
RUN pip install --no-deps --no-build-isolation --no-index . && pip check && rm -rf /root/.cache

# Runs as whatever non-root UID compose assigns (2001 receiver, 2002 publisher); no user is baked in.
USER 65534:65534
ENTRYPOINT ["python", "-m"]
CMD ["soc_collector.receiver"]
