# Image of the service `me-web` of the core profile `me` (concept section 4).
# The base image is pinned by digest; dependencies install only with their
# hashes from the lockfile. The service runs as an unprivileged user, needs no
# capability and reads the registry read-only from $PAPAIA_CONFIG_DIR.
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PAPAIA_CONFIG_DIR=/config

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin me

WORKDIR /srv
COPY docker/me/requirements.txt /srv/requirements.txt
RUN pip install --require-hashes --no-deps -r /srv/requirements.txt
COPY src/app /srv/app

USER 10001
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
# One worker: sessions live in this process (app/auth/session.py).
ENTRYPOINT ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-server-header", "--proxy-headers"]
