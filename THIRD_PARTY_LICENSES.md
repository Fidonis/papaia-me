# Third-party licenses

Every dependency is checked against [`license-allowlist.toml`](license-allowlist.toml)
by `make check-licenses`. The license was read from the package metadata of the
locked version (`uv.lock`) on 20.11.2026; the reason states why the dependency
is needed instead of own code. GPL and AGPL libraries are excluded.

## Runtime (shipped in the image)

| Package | Version | License | Reason |
| --- | --- | --- | --- |
| fastapi | 0.165.0 | MIT | HTTP service and server-rendered pages, same stack as papaia-manager |
| starlette | 1.10.0 | BSD-3-Clause | ASGI base of fastapi; streamed export response |
| uvicorn | 0.54.0 | BSD-3-Clause | ASGI server |
| jinja2, markupsafe | 3.1.6, 3.0.4 | BSD-3-Clause | Templates with autoescape |
| babel | 2.18.0 | BSD-3-Clause | gettext catalogues de/en |
| python-multipart | 0.0.34 | Apache-2.0 | Form posts of the pages |
| httpx, httpcore, h11, anyio, idna | 0.28.1, 1.0.9, 0.16.0, 4.16.0, 3.20 | BSD-3-Clause, MIT | Client to the sign-in service and the modules, with time limits |
| certifi | 2026.10.23 | MPL-2.0 (unmodified data, exception of the dependency policy) | CA bundle of httpx |
| pyjwt | 2.15.1 | MIT | Check of the ID token and of every exchanged module token |
| cryptography, cffi, pycparser | 50.0.2, 2.1.1, 3.12 | Apache-2.0 OR BSD-3-Clause, MIT-0, BSD-3-Clause | RS256 signature check for pyjwt |
| pyyaml | 6.0.3 | MIT | Reading the registry (`safe_load` only) |
| pydantic, pydantic_core | 2.14.4, 2.50.5 | MIT | Transitive (fastapi) |
| typing_extensions, typing-inspection, annotated-types, annotated-doc | 4.16.0, 0.4.5, 0.8.0, 0.0.7 | PSF-2.0, MIT | Transitive (fastapi, pydantic) |
| click | 8.5.1 | BSD-3-Clause | Transitive (uvicorn) |
| opentelemetry-api | 1.45.2 | Apache-2.0 | Transitive (fastapi) |
| papaia-kit | 0.1.2 | Apache-2.0 | Shared contract package of the platform: token exchange client, audit event check, check chain, audit writer, error envelope (`prefs`), catalog reader and personal-area contract schema; vendored with its digest in `kit.lock` |
| jsonschema, jsonschema-specifications, referencing, rpds-py, attrs | 4.26.0, 2025.9.1, 0.37.0, 2026.9.1, 26.1.0 | MIT | Transitive (papaia-kit: audit and envelope schemas) |
| pg8000, scramp, asn1crypto, python-dateutil | 1.31.6, 1.5.0, 1.5.1, 4.0.0 | BSD-3-Clause, MIT-0, MIT, BSD-3-Clause | Driver of `prefs-db` (PostgreSQL), pure Python, no weak-copyleft driver needed |
| tzdata | 2026.6 | Apache-2.0 | IANA time zone names for the check of `time_zone`, independent of the base image |

## Development and CI only (never in an artefact)

| Package | License | Note |
| --- | --- | --- |
| pytest, pluggy, iniconfig, pygments, packaging | MIT, BSD-2-Clause, Apache-2.0 OR BSD-2-Clause | Tests |
| beautifulsoup4, soupsieve | MIT | Accessibility checks on the rendered pages |
| ruff | MIT | Lint and format |
| mypy, mypy_extensions, librt, ast_serialize, pathspec | MIT, MPL-2.0 (pathspec, unmodified) | Type checks |
| types-pyyaml | Apache-2.0 | Type stubs |
| yamllint | GPL-3.0-or-later | Standalone tool, runs only in development and CI; not imported, not shipped |
| gitleaks | MIT | Secret scan in CI; release binary pinned by version and sha256 in the workflow |
| cosign | Apache-2.0 | Signs and verifies the image in the release workflow; release 2.4.1 installed by the pinned installer action |
| osv-scanner | Apache-2.0 | Vulnerability scan of `uv.lock` in CI; release binary pinned by version and sha256 |

## Container images

| Image | Version | License | Reason |
| --- | --- | --- | --- |
| `python` | 3.12.12-slim-bookworm, pinned by digest in `docker/me/Dockerfile` | PSF-2.0 (interpreter); Debian base with GPL system programs (aggregation, not linked by the module) | Runtime of `me-web` and `prefs`, same base as papaia Assist |
| `postgres` | 18.3, pinned by digest in `docker/me/compose.yaml` | PostgreSQL License | Database `prefs-db` of the local check; the core profile `me` brings its own pin |
| `node` | 20.19.5-slim, pinned by digest in `docker/assets/Dockerfile` | MIT (Node.js) | Asset build only (`docker/assets/Dockerfile`); nothing of it is shipped |
| `hadolint/hadolint` | v2.15.1, pinned by digest in the Makefile | GPL-3.0 | Lint tool, runs only in development and CI |

## Front end assets (vendored)

Built by `scripts/build_assets.sh` (`docker/assets/Dockerfile`) into
`src/app/static/`, with SHA-256 sums in `src/app/static/SHA256SUMS`. Same
versions and brand files as papaia Assist and papaia-manager. The pages need no
script library; `theme.js` is own code.

| Package | Version | License | Reason |
| --- | --- | --- | --- |
| tailwindcss | 3.4.17 | MIT | Build only: compiles `app.css`; not shipped |
| daisyui | 4.12.23 | MIT | Build only: components and themes inside `app.css` |
| @fontsource/manrope | 5.1.1 | OFL-1.1 | Brand font (headings), woff2 files unmodified |
| @fontsource/ibm-plex-sans | 5.1.1 | OFL-1.1 | Brand font (text), woff2 files unmodified |
