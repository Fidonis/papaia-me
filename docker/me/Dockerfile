# Image of the service `me-web` of the core profile `me` (concept section 4).
# The base image is pinned by digest; dependencies install only with their
# hashes from the lockfile, the kit from its vendored wheel. The service runs
# as an unprivileged user, needs no capability and reads the registry read-only
# from /registry (core profile `me`).
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

# The version comes from pyproject.toml (make image, release workflow); a build
# without it fails, so no image carries an empty or made-up version label.
ARG VERSION
ARG REVISION=unknown
RUN test -n "${VERSION}" || { echo "build argument VERSION is required" >&2; exit 1; }
LABEL org.opencontainers.image.title="papaia-me" \
      org.opencontainers.image.description="Personal settings area of the Fidonis AI Plattform" \
      org.opencontainers.image.vendor="Fidonis GmbH" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/Fidonis/papaia-me" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ME_REGISTRY_FILE=/registry/registry.yaml

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin me

WORKDIR /srv
COPY docker/me/requirements.txt /srv/requirements.txt
COPY vendor/papaia-kit/0.1.1 /srv/vendor/papaia-kit/0.1.1
RUN pip install --require-hashes --no-deps -r /srv/requirements.txt && rm -rf /srv/vendor
COPY src/app /srv/app

LABEL de.fidonis.platform-kit="0.1.1"

USER 10001
# The core profile `me` publishes it as ${ME_EXT_PORT:-8130}:8000.
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
# One worker: sessions live in this process (app/auth/session.py).
ENTRYPOINT ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header", "--proxy-headers"]
