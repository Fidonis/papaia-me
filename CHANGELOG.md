# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
semantic versioning.

## [Unreleased]

### Security

- CI scans the full history for secrets and the lock file for known
  vulnerabilities, and checks the sign-off of every commit and the title of
  every pull request.
- The copies of the other modules' recorded answers are pinned by digest and
  source commit (`tests/golden/<module>/PIN`); an altered copy fails `make
  lint`. Base images are pinned by version and digest and listed with their
  license.

### Changed

- Aligned with contract v1 of the core: registry in the rendered JSON shape
  with `scheme` and `port`, `time_range` as `start`/`end`, token exchange with
  `audience` and `scope=aud-<audience>`, widening runtime entries dropped
  instead of making the group read-only, error codes and `409
  not_allowed_now`, item states and allowed operations, `Idempotency-Key`.
- Accepts the shapes of the connected modules: plain write bodies, problem
  answers with `contract_code`, collections in the group answer, flat items,
  typed option values, a boolean narrowed by `runtime.options`, summary
  categories as a mapping.
- Image `ghcr.io/fidonis/papaia-me:0.1.0` on port 8000 with the setting names
  of the core profile `me`.

### Added

- Sign-in with authorisation code flow and PKCE, server-side session, CSRF
  protection, sign-out at the sign-in service.
- Token exchange with exactly one audience per module and a check of every
  issued token (issuer, audience, authorised party, person, lifetime,
  signature).
- Fresh sign-in on `step_up_required`, with the typed values kept.
- Read-only registry, closed field types, runtime narrowing, rejection of
  widening.
- Start page, settings pages, search, collections with create, end and renew,
  conflict handling (412) and partial operation.
- "Meine Daten": summary per module, streamed ZIP export, list of services
  that are not connected.
- German and English texts, German default; accessibility checks in the tests.
