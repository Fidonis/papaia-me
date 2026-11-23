# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
semantic versioning.

## [Unreleased]

### Changed

- The copies of Flow and Assist under `tests/golden/` are refreshed from the
  heads of their `releases/0.1.0` branches: Flow's summary names the retention
  periods in force and Flow's delegation list and revocation are copied; the
  data summary Assist records in version 2 is copied for the first time. A
  contract test requires purpose and retention in German and English for every
  category of every connected module, and replays the per-purpose revocation of
  Flow's delegation without a fresh sign-in (ME-09-A1, ME-14-A2, ME-14-A5).
- The copies of Flow and Assist under `tests/golden/` are taken anew from the
  heads of their `releases/0.1.0` branches; Flow records contract version 2.
  `make check-golden` fails when the copies of one module come from more than
  one commit.
- Removing a cookie (sign-in, sign-out, ended session) sends the same
  HttpOnly, Secure and SameSite attributes as setting it.
- The docs cite the core's contract as papaia ADR 0020; the references to the
  record number, branch and file before the integration state are gone.

- CI runs the PostgreSQL variants of the prefs store tests against a
  `postgres:18.3` service pinned by digest and fails on a skipped test
  (`make test-postgres`), and runs the backup check on every push
  (`make backup-check PORT=0`, Docker chooses the port).
- CI and the release workflow scan the built image and fail on fixable HIGH and
  CRITICAL findings (`make image-scan`, scanner pinned by digest); exceptions
  need a reason and an expiry (`docker/me/scan-exceptions.yaml`, checked in
  `make lint`). A fixture image with known findings proves that the scan fails.
- Base image `python:3.12.16-slim-bookworm` (was 3.12.12): the old base carried
  41 fixable HIGH and CRITICAL findings in Debian packages (OpenSSL, GnuTLS,
  Kerberos, PCRE2, Perl, APT, libcap2).

- Kit 0.1.0, the first public kit release (MIT license), vendored: wheel and
  npm package of the kit's reproducible release build, copied unchanged with
  their sha256 into `kit.lock` next to the release commit; `uv.lock`, the
  image's requirements and label and the third-party list follow. The brand
  link's accessible name starts with its visible text, installation name and
  suffix ("Musterfirma Testinstallation, Übersicht"), WCAG 2.5.3; description
  lists follow the width of their card, the sidebar column reaches the end of
  the page, the welcome step has no outline at rest and an unreachable card
  states its state before its body. The design check also fails on squeezed
  text (`narrow-text`) and on outlines without focus (`outline`).
- "Meine Daten" shows each category of a module as its own heading with a
  description list (count, purpose, retention, deletion) instead of one value
  joined by dots; the module cards are stacked.
- The overview's unreachable "Dokumente" card states the outage first and
  lists its settings pages as links; "Meine Aufgaben" has a section head with
  its count.
- The settings page of one module (`/groups/{module}`) shows its groups as
  linked cards; the head of a settings group is spaced as one stack.
- The design server's logo is a drawn mark, and its stand-ins carry demo
  values for notifications, deputies and the assistant.

### Added

- Proof of the remaining module-side MUSS criteria (MEB-039): two
  declarations of the role `reachability` stop the reading of the registry
  with a message naming both modules, and the last valid state stays
  (ME-07-A2); a group with a field type the area has no form for shows a note
  with a link into the module's own surface (ME-17-A2); JSON Schemas for
  `index.json` and the memory export in `docs/schemas/` (ME-10-A5); a test of
  the security headers of every page and the attributes of every cookie
  (ME-27-A3); `make check-contract` and a pinned copy of the core's decision
  record papaia ADR 0020 in `tests/golden/core/` (ME-23-A1, ME-25-A1, ME-29-A2); the operations
  guide names purpose, fields and retention of the access log (ME-35-A4), and
  the draft record of processing names the fields of the audit log
  (ME-37-A3).

- "In meinem Namen" names, per connected system, the services that may act
  there without a person, as information without a control ("Flow handelt
  nicht in Ihrem Namen.", ME-14-A4, MEB-036). Only titles from the platform
  catalog are shown.
- Traceability table of the MUSS criteria (`docs/traceability.md`), checked
  by `tests/test_traceability.py`, and a test that a module deactivated and
  rendered again disappears from the running area while all others stay
  unchanged (ME-01-A2, MEB-036).
- Operator-disabled notification channels: `PREFS_DISABLED_CHANNELS` switches
  `chat_window` or `mail` off for the installation (checked at start). `prefs`
  answers `GET /api/v1/channels` with each channel and its state for the
  person and for the notify service accounts, refuses a write that newly
  chooses a switched-off channel (`422`, contract code `channel_disabled`) and
  keeps a stored choice. The page "Benachrichtigungen" greys the option out
  with "Von der Verwaltung abgeschaltet." and, when the preferred channel is
  off, names the channel messages take instead.

- Reminders pages (`/reminders`, `/reminders/{reminder_id}`, `/reminders/new`,
  MF-15, ME-06, ME-48, ASS-47): the assistant's reminders collection (role
  `reminders`, contract version 2) in the three groups of the display table
  of states, each time with its weekday in the reminder's own time zone
  (pattern 9). Reminders are changed, called off after a pattern 4 dialog,
  marked done, snoozed by an hour and restored with `If-Match` and an
  `Idempotency-Key`; a new reminder is created from a plain form without any
  language model, with quick choices and a check of the weekday before
  saving. A foreign or deleted reminder answers 404 alike.

- Memory page (`/memory`, `/memory/{entry_id}`, MF-14, ME-03, ME-04, ME-05):
  the entries of the assistant's memory collection (role `memory`, contract
  version 2) in pages of 50 with the module's search, each as plain text with
  its label as a sentence, its origin and its expiry. An entry is corrected
  with `If-Match` and an `Idempotency-Key` ("Geändert.", a refusal such as a
  blocked topic shown with its reason), deleted after a pattern 5 dialog that
  names it ("Gelöscht. Kennung: <id>"), and the whole memory is deleted after
  a fresh sign-in and the number of entries typed in, with the module's
  receipt. Navigation, overview and "Meine Daten" lead to the page; the
  generic group page of the collection forwards to it. The memory export also
  takes a module whose summary names the category `memory`.

- Correction and deletion per module (`/data/{module_name}`, MF-32, ME-11,
  ME-37): every category shows its deletion route with the module's reason. A
  category of mode `self` is deleted after a fresh sign-in and a pattern 5
  confirmation with the number of entries; the module's `erasure_receipt` is
  checked against the kit schema and shown as "<n> <Kategorie> gelöscht.
  Kennung: <receipt_id>". A category of mode `request` is registered in the
  module ("Löschung beantragen", "Berichtigung beantragen", optional note);
  the area then shows the prepared text with module, category, date and
  request id, the installation's data protection contact and a `mailto:` link,
  or "Kontakt nicht hinterlegt, bitte an die Verwaltung wenden". Without a
  route in the module the request is only guided and nothing is sent. Memory
  and reminders point to their own pages. Each deletion or request writes one
  `papaia.audit/1` row (`me.erase`, `me.erasure_request`,
  `me.rectification_request`) with the correlation id the module received and,
  for a deletion, the number deleted.
- My data overview and export (ME-09, ME-10, ME-37): "Meine Daten" shows per
  module a table of categories with count, purpose, retention and deletion
  route; a module that does not answer is named with "Die Übersicht ist
  deshalb unvollständig"; services without an overview (chat, model access,
  sign-in) are listed under "Ohne Einzelanzeige" with the installation's data
  protection contact. The export `papaia-meine-daten-<date>.zip` comes from
  `build_archive()`, which knows neither sessions nor HTTP: one JSON file per
  module, `index.json` with creation time, installation, contract version,
  status (`ok`, `missing`, `truncated`, `unavailable`), file and size per
  module and the services not connected, and `LIESMICH.txt` in German and
  English. The privacy document maps the four rights per module and data
  category to a place in the area or a request.
- "In meinem Namen" (`/delegations`, ME-14, PLT-58, MF-17): the delegations
  Flow and the assistant hold for the person, one row per purpose with grant,
  last use and end dates computed from the installation's delegation lifetime
  in the platform catalog (E-22); revocation at the holder after a pattern 4
  dialog without a fresh sign-in, with a receipt and one audit row; links to
  the holders' grant pages with `return_to=me:delegations:-`.
- "Meine Anbindungen" (`/integrations`, MF-16, ME-12, ME-15, PLT-10): one card
  of the same build per catalog connection for persons, with kind, state and
  the person's rights from the connection's `describe_access`, asked with the
  person's token for exactly that connection; summary only, no names, nothing
  kept. "Keine Rechteauskunft verfügbar" without the operation or with an
  answer outside the contract; "Kein Zugang" with the installation's contact.
- Activity page `/activity` (MF-18, GV-31): the person's own writes from each
  module's `data.activity` (table "Wann", "Wo", "Was", "Wer", "Kennung", newest
  first, filters for module and 7/30/90 days) and every audit log read with a
  person filter about her from `papaia-audit` `GET /v1/me/reads` (time, role,
  period; never the auditor's name). New settings `ME_AUDIT_URL` and
  `ME_AUDIT_CLIENT_DIR`; answers outside the contract are not shown.

- Page "Benachrichtigungen" (`/notifications`, MF-12, ME-07, PLT-84-A1):
  preferred channel, fallback channel, fallback delay, quiet hours with days
  and time zone as one group of `prefs`, read and written with the person's
  token of the audience `papaia-prefs` (`ME_PREFS_URL`). The form is checked
  with the store's rules first, unknown fields are refused, a save sends
  `If-Match` and offers "Rückgängig"; one `me.write` audit row per write.
- Language, appearance and time zone (MF-13, ME-08, PLT-28): the page
  `/groups/platform` reads and writes the person's record in `prefs` with a
  token of the audience `papaia-prefs` (`ME_PREFS_URL`), with conflict
  handling by etag, field-named refusals, "Auf Standard zurücksetzen"
  (`ME_DEFAULT_TIME_ZONE`) and "Rückgängig". The frame's `/_kit/language` and
  `/_kit/appearance` write the same record; every save sets the cookie
  `pk_ui` so other modules follow on their next page. `/groups/<module>` lists
  a module's groups (MF-11). Audit rows `platform_settings`, `language`,
  `appearance`, `sidebar` without values.

- Accessibility baseline (ME-42, PLT-75): after saving or after an error the
  focus is on the message, errors are alerts; the search page has its own
  search field; a required person field says "(Pflicht)" and carries
  `aria-required`; pages without a session name the area in their title.
  `ui/a11y-known.yaml` holds the known violations (empty). Tests of structure,
  keyboard walkthrough, messages and the kit's focus and motion rules.

- Page states, write pattern and undo: the kit's texts for a stopped or broken
  module, "Nicht gefunden oder nicht erlaubt" and messages in three parts with
  the correlation id; a page instead of a redirect when the sign-in service
  does not answer; `me.module_invalid` for answers too large or outside the
  contract. `ui/write-actions.yaml` classifies every writing action. "Rückgängig"
  for 15 s after a reversible write (`POST /undo` with the module's
  `undo_token`, or the previous values for version 1 groups, refused after the
  window); a dialog page before ending or deleting an entry, focus on
  "Abbrechen", and a receipt with the id afterwards.

- Kit frame on every page: brand, module switcher, navigation, account menu
  and page header from `papaia_kit.ui.render_shell` (vendored with
  its digest in `kit.lock`); the kit's files are served under
  `/_kit/<version>/`, the logo under `/_kit/brand/logo` with its digest
  checked. The frame's forms `/_kit/sidebar`, `/_kit/appearance` and
  `/_kit/language` need session and CSRF token, take one field only and write
  an audit row. `python -m app.shell --input <file>` renders a shell input for
  the markup conformance.
- Overview: one tile per module of the catalog the person may open, running
  modules she may not open greyed with the installation's contact, and "Meine
  Aufgaben" with the list and count of the kit's task collector and a hint
  line per source that does not answer. Help page `/help` with the area's
  terms from the kit's glossary. Page list part `ui/pages.yaml`.
- `ME_INSTALLATION_NAME`: name of the installation in page titles while the
  catalog has no branding.

- Schema migrations of `prefs-db`: `prefs` applies numbered migrations at
  start in one transaction and records them in `prefs_schema`; a database of
  release 0.1.0 is taken over with its rows, a failing step changes nothing
  and stops the start, a database of a newer release is refused.
- Backup declaration `docker/me/backup.yaml` (nothing of `me-web`, the
  rendered registry, `prefs-db` as a logical dump with its load command),
  checked by `make check-backup` in `make lint`; `make backup-check` dumps and
  loads `prefs-db` with the declared commands against PostgreSQL. Operations
  guide `docs/betrieb-installation-upgrade-sicherung.md`: no own state, sessions
  end with every restart, one instance only.

- Personal-area contract version 2 next to version 1: declarations are checked
  against the kit's schema `me-contract.v2` (vendored with its
  digest in `kit.lock`); modules of version 2 are taken from the platform
  catalog `platform/services.json` (entry of kind `me`, kit catalog reader,
  `ME_CATALOG_FILE`). A declaration without its catalog entry, or an entry
  without a declaration, does not appear; a new module appears without a
  restart.
- Module client of version 2: `Idempotency-Key` on every write,
  `X-Papaia-Correlation-Id` on every call, stale with the current ETag,
  `conflict` and `undo_expired`, operation id, undo token and receipt,
  `delete_all` and `undo`; one `papaia.audit/1` caller row per write.
- Pages: a version 2 module's `conflict` and `undo_expired` are told to the
  person with what to do next (reload, or that the undo is over) instead of the
  general refusal.
- Separation per person: a sign-in into a session another identity took over
  (`impersonator` or `act` in the token) is refused with a message and one
  `papaia.audit/1` row naming both identities; a refresh into such a session
  ends it. Sign-out and a new sign-in send `Clear-Site-Data`; every page also
  carries `Pragma: no-cache` and `Expires: 0`. The operations guide
  `docs/betrieb-trennung.md` names the remaining ways and their measures.

- Stack-agnostic suites in `tests/acceptance/` that take only addresses and
  test persons: a conformance program for a module API (`make conformance`;
  every declared group read, each operation with conflict, missing version,
  field error and fresh sign-in; version 2 against the kit's schema) and a
  suite that drives the area in a stack without scripts (`make acceptance`;
  sign-in at the realm, overview, every group read and saved, export,
  sign-out).

### Removed

- `POST /language`: the account menu's `/_kit/language` replaces it (MF-13).
- `tests/golden/core/registry.yaml` and its test: the copy was pinned to a
  superseded draft branch of the core; the current core does not render
  `personal-settings/registry.yaml` yet. The registry format stays covered by
  `tests/fixtures/registry.yaml`.

### Changed

- Settings, confirmation and state pages use the kit's form components
  (MF-44, patterns 2, 4, 5 and 8): every setting is a kit field with label or
  legend, hint ("Standard: …") and error linked through `aria-describedby`;
  groups are fieldsets with a legend, the ordered choice is a list with the
  symbol buttons "nach oben" / "nach unten" (names unchanged, ME-42-A5), the
  person search one inline row, the form actions one primary button. The head
  of a group names module and data class as a description list; entries are
  list rows with "Weitere Aktionen", the empty state, notices, the undo toast,
  not found, error and fresh sign-in pages follow the kit's layouts.
  Connections, delegations and activity use the same rows, cards and empty
  states. `make design` covers `/notifications`, `/delegations` and
  `/integrations` too; `ui/design-known.yaml` is empty.
- The overview, "Meine Daten", the search and the help are built from the
  macros of the kit (MF-06, MF-07, ME-01, PLT-71): module tiles with symbol,
  purpose and lock, "Meine Aufgaben" as list rows with weekday and count,
  groups as cards (`unavailable` for a module that does not answer), one card
  per module on "Meine Daten", search hits as list rows with an empty state,
  help sections as cards. The order of the blocks and the texts stay.
- Welcome of the overview (UXA-P13): three steps of the kit's `pk-welcome`,
  recorded as seen in `prefs` (`welcome_seen.me`), started again from the help.
- The design check also runs on `/data`, `/search` and `/help`.

- The kit's design layer, component macros and design checks: the area's
  Jinja2 environment offers the kit's macros
  (`papaia_kit.ui.extend_environment`). Error messages and toasts carry the
  kit's symbols and tone as the kit requires; the page without a session
  carries `<meta name="papaia-kit">` too. New: `make design` and the CI job
  `design` run the kit's `pk-conform --design` on the overview and
  `/groups/platform` in both themes; findings that wait for the page rebuild
  are listed in `ui/design-known.yaml` (PLT-83, PLT-24).

- Sign-out ends on `/_kit/signed-out` (`/auth/signed-out` answers `308`);
  `Referrer-Policy` is `same-origin` so the frame's forms return to their
  page. The own stylesheet, theme script, fonts and their build
  (`make assets`, `docker/assets/`) are removed: the kit's are the only ones.
- `me-web` in `docker/me/compose.yaml` mounts `/tmp` as a 16 MiB `tmpfs` with
  `noexec`, `nosuid` and `nodev`.

- A refused declaration is logged with file name and JSON Pointer; an
  unreadable registry keeps its last valid state. A module whose answer names
  another contract generation than its declaration is shown read-only.
- The create form's own key is a UUID, so a version 2 module takes it as its
  `Idempotency-Key`; a key it cannot take is replaced by a fresh one instead of
  failing the request.
- `jsonschema` is declared as a direct dependency (the v2 check uses it).

### Security

- A version 2 declaration whose `exposes` entry belongs to another add-on
  (catalog `provider`), or names an entry an earlier declaration already
  took, is refused at `/exposes`; Me never writes to another module under a
  declaration's title.

- Fresh sign-in for sensitive operations (ME-33): the full export and the new
  export of the memory need a sign-in of at most 300 seconds, start from a
  confirmation form (`POST`, form token) and run once per confirmation after
  the fresh sign-in; cancelling changes nothing. The step-up asks the sign-in
  service for `max_age=300`. A module's `step_up_required` on the export is
  honoured. Each export and each refusal is written as a `papaia.audit/1` line.

- Token exchange goes through the platform kit (`papaia_kit.exchange`,
  vendored with its digest in `kit.lock`): one audience per request, refused
  locally otherwise; the answer is checked against the exchange contract and
  then by the area (signature, issuer, lifetime).
- The session cookie is signed with `ME_SESSION_SECRET` (HMAC-SHA-256, at least
  32 bytes, required).
- Back-channel sign-out at `POST /auth/backchannel-logout` (OpenID Connect
  Back-Channel Logout 1.0): ends every session of the provider session or person
  and drops the exchanged tokens.
- Writing requests from another origin (`Origin`, `Sec-Fetch-Site`) are refused.
- Sign-outs and refusals are written as `papaia.audit/1` lines (log `papaia.audit`).

- CI scans the full history for secrets and the lock file for known
  vulnerabilities, and checks the sign-off of every commit and the title of
  every pull request.
- The copies of the other modules' recorded answers are pinned by digest and
  source commit (`tests/golden/<module>/PIN`); an altered copy fails `make
  lint`. Base images are pinned by version and digest and listed with their
  license.

### Changed

- The assistant module is called "Assistant" in German too, without an
  article ("Gespräch mit Assistant"); a word check fails on the replaced name
  "Assistenz" in every text this repository owns.
- The declaration of Assist under `tests/golden/assist/` is now the
  `personal_settings:` section of its add-on manifest
  (`deploy/papaia-addon/papaia-app.yaml`, contract version 2), pinned to a
  state of `Fidonis/papaia-assist` that carries the name "Assistant"; it was
  a file of a superseded draft branch of the core. Assist records its answers
  on its version 1 routes only while the area speaks version 2 with it, so its
  recorded answers and their replay tests are dropped until Assist records
  version 2.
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

- Documents for the works council and the data protection officer (ME-39,
  MF-33): `docs/privacy/mein-bereich.md`, the area's file of the platform's
  data protection package, and the review sheet `docs/privacy/pruefbogen.md`
  for two named reviewers. A test keeps links, criteria and the logged
  operations, fields, readers, volume and fresh sign-in window in step with
  the code.

- Release workflow for tags `vX.Y.Z` only: multi-arch image (`linux/amd64`,
  `linux/arm64`) with SBOM, signed by digest with the release key into
  `ghcr.io/fidonis/papaia-signatures`, verified after signing
  (`docs/release.md`). `scripts/verify_signature.py` checks a downloaded
  signature without cosign.
- One version in `pyproject.toml`; the image carries it in the label
  `org.opencontainers.image.version`, and `make check-release` fails when the
  Makefile, the Dockerfile or the compose file name another one.
- Preference store `prefs` (`python -m prefs`, port 8080, database
  `prefs-db`): notification channels, waiting time of the fallback channel,
  quiet hours with days, time zone, language, appearance and the welcome hint
  per surface, read and written by the person only through
  `/api/v1/preferences/me` with `If-Match`; every write audited with field
  names only.
- `GET /api/v1/preferences/{sub}` in `prefs` for the notify service accounts
  with the realm role `prefs-read`: only `preferred_channel`,
  `fallback_channel`, `fallback_after`, `quiet_hours` and `time_zone`
  (optionally narrowed with `fields=`); `locale`, `appearance`, `welcome_seen`,
  any other attribute and every write by a service account are refused with
  `forbidden_or_not_found` and audited.
- papaia-kit, vendored with its digest (`kit.lock`).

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

### Fixed

- Wiring into the platform (MF-50 No. 4, 5, 6; MF-05; ME-26, ME-27, ME-28):
  the variables the image reads are listed once in `src/app/env-contract.json`
  (in the image `/app/env-contract.json`) and checked against the compose
  files and `.env.example` by `make check-env-contract`; `LOG_LEVEL` is read;
  a variable given but not read is named at start without its value. The
  area's address comes from the catalog entry `me`. `?from=` is resolved with
  the kit's `resolve_from` into "Zurück zu <Modul>" and passed on through
  sign-in, forms, confirmation dialogs and the page after saving; `/me` leads
  to the overview. `me-web` publishes no host port; direct access only with
  `docker/me/compose.direct-port.yaml` on the loopback.
