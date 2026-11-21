# Front end assets of the pages, built the same way as in papaia Assist and
# papaia-manager: pinned fonts and Tailwind with daisyUI. Node is used only
# here; nothing of it reaches the service image. The pages need no script
# library: every action is a plain form (concept 3.4).
#
# Build and export into src/app/static/ (scripts/build_assets.sh):
#   docker build -f docker/assets/Dockerfile --output type=local,dest=src/app/static .

FROM node:20.19.5-slim@sha256:9e70124bd00f47dd023e349cd587132ae61892acc0e47ed641416c3e18f401c3 AS build
WORKDIR /build

ARG TAILWIND_VERSION=3.4.17
ARG DAISYUI_VERSION=4.12.23
ARG FONTSOURCE_MANROPE_VERSION=5.1.1
ARG FONTSOURCE_IBM_PLEX_SANS_VERSION=5.1.1

RUN npm install --no-save --no-audit --no-fund \
        tailwindcss@${TAILWIND_VERSION} \
        daisyui@${DAISYUI_VERSION} \
        @fontsource/manrope@${FONTSOURCE_MANROPE_VERSION} \
        @fontsource/ibm-plex-sans@${FONTSOURCE_IBM_PLEX_SANS_VERSION}

COPY docker/assets/tailwind.config.js docker/assets/tailwind.brand.css docker/assets/tailwind.app.css ./
COPY src/app/templates/ ./templates/

RUN mkdir -p /static/fonts/files \
    && cp node_modules/@fontsource/manrope/files/manrope-latin-500-normal.woff2 \
          node_modules/@fontsource/manrope/files/manrope-latin-700-normal.woff2 \
          node_modules/@fontsource/manrope/files/manrope-latin-800-normal.woff2 \
          node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-400-normal.woff2 \
          node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-500-normal.woff2 \
          node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-600-normal.woff2 \
          /static/fonts/files/ \
    && cat tailwind.brand.css tailwind.app.css > tailwind.input.css \
    && npx tailwindcss -c tailwind.config.js -i tailwind.input.css -o /static/app.css --minify

FROM scratch
COPY --from=build /static/ /
