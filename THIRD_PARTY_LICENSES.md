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
| papaia-kit | 0.3.1 | MIT | Shared contract package of the platform: token exchange client, audit event check, check chain, audit writer, error envelope (`prefs`), catalog reader and personal-area contract schema; vendored with its digest in `kit.lock` |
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
| @papaia/kit (npm package, 0.3.1) | MIT | `pk-conform` of the design check (`make design`, CI job `design`); npm package of the kit's release build at the commit in `kit.lock`, vendored next to the wheel with its sha256 there, kit license and third-party list inside; excluded from the image |
| playwright-core | Apache-2.0 | Browser driver of `pk-conform`; 1.65.1 as the kit pins it, locked with its integrity in `scripts/design/package-lock.json` |
| axe-core | MPL-2.0 (unmodified) | Accessibility rules run by `pk-conform`; 4.14.1 as the kit pins it, locked like playwright-core |
| Chromium | BSD-3-Clause and others | Browser build of playwright-core 1.65.1, downloaded by `scripts/design-tools.sh` for the design check only |

## Container images

| Image | Version | License | Reason |
| --- | --- | --- | --- |
| `python` | 3.12.16-slim-bookworm, pinned by digest in `docker/me/Dockerfile` | PSF-2.0 (interpreter); Debian base with GPL system programs (aggregation, not linked by the module) | Runtime of `me-web` and `prefs`; Python 3.12 on Debian 12 like papaia Assist, patch release kept free of fixable HIGH and CRITICAL findings (`make image-scan`) |
| `postgres` | 18.3, pinned by digest in `docker/me/compose.yaml` | PostgreSQL License | Database `prefs-db` of the local check; the core profile `me` brings its own pin |
| `hadolint/hadolint` | v2.15.1, pinned by digest in the Makefile | GPL-3.0 | Lint tool, runs only in development and CI |
| `registry` | 2.8.3, pinned by digest in `scripts/release_dry_run.py` | Apache-2.0 | Local registry of the release dry run (`make release-dry-run`) on 127.0.0.1; runs only in development, never shipped |

## Front end assets

The area ships no stylesheet, script or font of its own. The frame's
stylesheet, script, symbols and fonts are files of the vendored `papaia-kit`
wheel (`papaia_kit/_data/dist/`), served unchanged under `/_kit/<version>/`;
their licenses (OFL-1.1 for the fonts, ISC and MIT for the symbols) travel
inside the wheel next to the files.
