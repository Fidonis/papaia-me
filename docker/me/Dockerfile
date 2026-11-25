# Image of the services `me-web` and `prefs` of the core profile `me` (concept
# section 4, architecture D-02). The base image is pinned by digest;
# dependencies install only with their hashes from the lockfile, the kit from
# its vendored wheel. The services run as an unprivileged user and need no
# capability. `me-web` (default entry point) reads the registry read-only from
# /registry; `prefs` starts with `python -m prefs` and listens on 8080.
FROM python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

# The commit time (make image and the release pass it): every step below that
# writes a date uses it instead of the build time, e.g. useradd for the last
# password change in /etc/shadow (docs/release.md, "Reproducible build").
ARG SOURCE_DATE_EPOCH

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

RUN useradd --system --no-log-init --uid 10001 --no-create-home --shell /usr/sbin/nologin me

WORKDIR /srv
COPY docker/me/requirements.txt /srv/requirements.txt
COPY vendor/papaia-kit/0.1.0 /srv/vendor/papaia-kit/0.1.0
# pip writes no byte code; compileall writes it with a hash of the source in
# the header instead of the install time, so two builds give the same bytes.
# unchecked-hash: the image file system is read-only at run time, so a source
# never changes under its byte code. src/app and src/prefs stay uncompiled.
RUN pip install --require-hashes --no-deps --no-compile -r /srv/requirements.txt \
    && python -m compileall -q -j 1 --invalidation-mode unchecked-hash \
       "$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" \
    && rm -rf /srv/vendor
COPY src/app /srv/app
COPY src/prefs /srv/prefs
# The variables this image reads (MF-50 No. 4, ME-26-A1); the core compares its
# compose file and .env.example with this file of the pinned image.
COPY src/app/env-contract.json /app/env-contract.json

LABEL de.fidonis.platform-kit="0.1.0"

USER 10001
# No host port: me-web (8000) is reached through the edge proxy only, prefs
# (8080) only inside the platform network (MF-50 No. 6, ME-27-A1).
EXPOSE 8000 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
# One worker: sessions live in this process (app/auth/session.py).
ENTRYPOINT ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header", "--proxy-headers"]
