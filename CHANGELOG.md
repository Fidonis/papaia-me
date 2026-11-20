# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
semantic versioning.

## [Unreleased]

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
