# papaia Me

The personal settings area of the Fidonis AI Plattform. A person signs in once
and sees, in one place, the settings that each connected module keeps about
them: notification channels, quiet hours, deputies, the name of their
assistant. They change them there, and they see what the platform knows about
them under "Meine Daten", with an export as a ZIP archive.

The area keeps nothing itself. Every module stores and checks its own values;
the area reads the declaration of each module from a registry, renders a safe
form for it, and talks to the module with a token that is valid for that one
module only.

References such as `ME-07-A7` or `MF-12` in this README and in `docs/` name
requirements of the papaia suite; [docs/requirement-ids.md](docs/requirement-ids.md)
explains them.

## How it works

1. **Sign-in.** Authorisation code flow with PKCE against the platform's
   sign-in service, confidential client `papaia-me`. Tokens stay on the server;
   the browser holds one random session cookie, signed with `ME_SESSION_SECRET`
   (at least 32 bytes; `me-web` does not start without it).
2. **Registry.** The core renders `personal-settings/registry.yaml` (JSON) with
   the modules, their groups and fields; the area mounts it read-only and
   re-reads it when it changes. Field types form a closed set: `boolean`, `choice`, `multi_choice`,
   `ordered_multi_choice`, `integer`, `text`, `time_range`, `date`, `person`.
   Contract version 1 and version 2 run side by side (`API_MIN = 1`,
   `API_CURRENT = 2`). A version 2 declaration is checked against the schema
   `me-contract.v2.schema.json` of the vendored platform kit (no copy in this
   repository); it adds `multiline_text`, `datetime`, `recurrence` and
   `provenance` (shown as text here and changed in the module for now),
   `editable` and `content` per field, group roles, the operations `update`,
   `delete` and `delete_all`, and data categories. A refused declaration is
   logged with the file name and the JSON Pointer of the place; the other
   modules stay, and an unreadable registry keeps its last valid state. A
   declaration of a newer version is shown read-only.
3. **Catalog.** Which modules of version 2 exist comes from the platform
   catalog `platform/services.json` (`ME_CATALOG_FILE`, default
   `$PAPAIA_CONFIG_DIR/platform/services.json`), read with the kit's catalog
   reader (schema, `content_hash`, last valid state, checked at most every
   30 s). A declaration names its catalog entry of kind `me` in `exposes`;
   address, base path and audience come from that entry only. The entry must
   belong to the declaring add-on (its `provider`, unless a core profile
   provides it), and no two declarations may name the same entry. A declaration
   without that entry does not appear, nor does an entry without a
   declaration; a new module appears within 60 s without a restart. A stopped
   module is listed and shown as not reachable.
4. **One token per module.** For each call the area exchanges its token
   through the platform kit's exchange client (`audience` and
   `scope=aud-<audience>`, never two audiences) for a token with exactly the
   module's audience (at most 300 s) and checks the issued token (signature,
   issuer, audience, `azp`, `sub`, `sid`, lifetime) before it is used. The
   module takes the person from `sub`.
5. **Frame and pages.** Every page is the content of `main` in the frame of
   the platform kit (`papaia_kit.ui.render_shell`): brand, module switcher,
   navigation, account menu and page header come from the kit and the catalog,
   so the area reads and looks like every other module. The area ships no
   stylesheet, script or font of its own; the kit's files are served from the
   vendored wheel under `/_kit/<kit version>/`, the installation's logo under
   `/_kit/brand/logo` only while its SHA-256 equals `branding.logo_sha256`.
   The frame's forms (`/_kit/sidebar`, `/_kit/appearance`, `/_kit/language`)
   need the session and its CSRF token, accept only their one field, write one
   audit row without the value and answer `303` back to the page they came
   from; language and appearance are written to `prefs` (item 6). Signing out
   ends on `/_kit/signed-out`. The overview lists one tile
   per module of the catalog the person may open, greys the running ones she
   may not (with the installation's contact); Mein Bereich itself has no tile.
   A tile's sentence is the catalog's summary of the surface, else the
   description of its entry. Every page names a module by the title of its
   surface in the catalog (the provider of the surface is the declaration's
   `module` or `papaia-<module>`); only a module without a surface keeps the
   title of its declaration. The overview also shows "Meine Aufgaben": the
   list and the count of the kit's task collector (`papaia_kit.tasks.collect`,
   one exchanged token per source, CA `papaia-tasks.pem` in the module CA
   folder), with a hint line for a source that does not answer. `/help`
   explains the area's terms from the kit's glossary. The overview, "Meine
   Daten", the search and the help are built from the kit's macros (tiles,
   section heads with count, list rows, cards, description lists, empty
   states). On the first visit the overview shows the kit's welcome in three
   steps; "Weiter" and "Überspringen" are plain forms (`/welcome/next`,
   `/welcome/skip`), and the last step or a skip records `welcome_seen.me` in
   `prefs` with the person's token and one audit row. The area keeps nothing
   of it; the help page starts the welcome again (`/help/welcome`). The pages are listed for
   the platform's page list in `ui/pages.yaml` (`papaia.pages-part/1`).
   Without a catalog branding, titles end in `ME_INSTALLATION_NAME`.
6. **Language, appearance and time zone.** `/groups/platform` shows the
   person's language, appearance and time zone from the core service `prefs`
   (`ME_PREFS_URL`, default `http://prefs:8080`), read and written with a
   token of the audience `papaia-prefs`; the frame's `/_kit/language` and
   `/_kit/appearance` write the same record. A save sends the etag of the form
   (`If-Match`); a change made elsewhere in between is refused with a conflict
   notice. Values outside the closed sets of `prefs` are refused before any
   call and named by their field. "Auf Standard zurücksetzen" writes the
   browser's language, the system's appearance and `ME_DEFAULT_TIME_ZONE`;
   "Rückgängig" brings the previous values back within the undo window. After
   a save the area sets the session cookie `pk_ui = <appearance>.<locale>.<etag>`
   (readable by the kit's script), so other modules take the new values over
   on their next page without a new sign-in. With `ME_COOKIE_DOMAIN` (a
   lower-case host name such as `papaia.example.org`; the core passes its
   platform domain) `pk_ui` and the frame's `pk_sidebar` are set for that
   domain, so every module below it reads them; empty, both are cookies of the
   area's own host. A domain that does not cover the host of `ME_PUBLIC_URL`
   stops the start, because a browser would drop both cookies. Before every
   page the area compares the etag in `pk_ui` with the record its session took
   language and appearance from and reads `prefs` again only when they differ,
   so a change made in another module is in the first byte of the next page; a
   `pk_ui` with an older etag than the record is renewed with that page. A
   failed read keeps the session's values and is not tried again for 30
   seconds. When the provider refuses the token
   exchange for `papaia-prefs` (for example while the pairing waits for
   approval), the area says that it has no access yet and names the contact
   point (403) instead of "try again later", and audits the attempt as
   `denied` with `error_code: exchange_refused`. `/groups/<module>` lists the
   groups a module declared for this page (groups with a role have their own
   pages) with a link to each form. Every write attempt leaves one audit row
   (`platform_settings`, `language`, `appearance`) without values.
7. **Forms.** A module may narrow the declared options and bounds at runtime;
   an entry that would widen them is dropped. Pages work without JavaScript and follow WCAG 2.1 AA.
8. **Partial operation and page states.** Modules are read in parallel with
   two seconds each. A module that does not answer, answers 5xx, more than
   256 KiB or outside the contract is shown with the kit's sentence "<Modul>
   ist gerade nicht erreichbar." and no values; saving there is closed, the
   other modules work as usual. An answer too large or outside the contract is
   logged as `me.module_invalid` without content, and `/readyz` stays positive.
   If the sign-in service does not answer, `/auth/login` shows a page that
   says so (HTTP 503) instead of redirecting, and `/readyz` is negative. An
   unknown, foreign or refused address answers 404 with the kit's page "Nicht
   gefunden oder nicht erlaubt" and a reference that is in the log.
   Messages never show a module's own text: each refused write reads in the
   kit's three parts (what happened with its consequence, what to do,
   "Kennung: <correlation id>"), including stale versions, rate limits with
   the minutes from `retry_after`, maintenance and an expired undo.
9. **Writes.** Saving sends `If-Match`; a change made elsewhere in between is
   reported and the current version reloaded. Version 2 writes also carry an
   `Idempotency-Key` (a UUID as a structured-field string) and every call an
   `X-Papaia-Correlation-Id`; the answer tells apart stale (with the current
   ETag), a reused key (`conflict`) and an expired undo, and carries the
   operation id, the undo token or the deletion receipt. Each write leaves one
   `papaia.audit/1` row of the caller with that correlation id and without
   values. A runtime entry beyond a version 2 declaration leaves the group
   read-only and is logged as `me.declaration_mismatch`. Sensitive groups may ask for a
   fresh sign-in, which the module checks. A writing request whose `Origin` or
   `Sec-Fetch-Site` names another site is refused, in addition to the form token.
   Every writing action is classified in `ui/write-actions.yaml` ("umkehrbar",
   "endgültig", "wirkt auf andere"); a test keeps the file and the routes in
   step. A reversible write shows "Gespeichert." with "Rückgängig" for the
   kit's window of 15 s: version 2 modules hand an `undo_token`, sent back
   through `POST /undo` only if this session received it within the window;
   version 1 groups get their previous values written back with the new ETag
   within the same window, and nothing after it. Ending or deleting an entry
   first shows a dialog as its own page (`GET …/items/<id>/<operation>`) that
   names the object, with the default focus on "Abbrechen"; the write runs
   only from the dialog's form and ends with a receipt "Ausgeführt am <Zeit>.
   Kennung: <correlation id>", the id of its audit row.
10. **Sensitive operations.** The full export (`/data/export`), the export
   of the memory (`/memory/export`), deleting the whole memory
   (`/memory/delete-all`) and the deletion of a data category
   (`/data/{module_name}/{category_id}/erase`) need a sign-in of at most 300 seconds. All
   start from a confirmation form, never from a plain link. With an older
   sign-in the area shows "Bestätigen Sie, dass Sie es sind" and leads through
   a fresh sign-in (`prompt=login`, `max_age=300`); back from it the person
   confirms the same operation once more, and one confirmation runs it once.
   Cancelling, here or at the sign-in service, changes nothing and returns to
   the page the operation started from. The module's own check of `auth_time`
   in the exchanged token stays the control: its `step_up_required` leads
   through the same fresh sign-in.
11. **Sign-out.** Signing out here ends the session, drops the exchanged tokens
   and ends the session at the sign-in service. The sign-in service ends
   sessions here through `POST /auth/backchannel-logout` (OpenID Connect
   Back-Channel Logout 1.0); the realm client `papaia-me` names
   `http://me-web:8000/auth/backchannel-logout` as its back-channel logout URL.
   Sign-outs and refusals are written as `papaia.audit/1` lines to the log
   `papaia.audit` and handed to `prefs` for delivery (see "Audit delivery").
12. **Separation per person, no insight for the administration.** The area has
   no address and no control to choose another person, and no administration
   view; realm roles change nothing here. A parameter or header naming another
   person is ignored, and an entry id of another person answers "not found"
   exactly like an unknown id. A sign-in whose tokens name an acting identity
   (`impersonator` or `act`) is refused with a message and one audit row that
   names the acting identity and the person; a refresh that turns into such a
   session ends it. Every page is sent with `Cache-Control: no-store`,
   `Pragma: no-cache` and `Expires: 0`; signing out sends `Clear-Site-Data`, as
   does a new sign-in in the same browser. `me-web` keeps no content: no volume,
   a read-only file system and a 16 MiB `/tmp` in memory. The ways that remain
   (password reset by the administration, database and backup of the modules)
   and their measures are described in German in
   [docs/betrieb-trennung.md](docs/betrieb-trennung.md).
13. **Meine Anbindungen.** `/integrations` shows one list with a row of the
   same build per connection: every catalog entry of kind `mcp` that accepts
   persons, so an add-on installed through the catalog appears without a
   change here and disappears with its entry. A row names the connection, its
   kind (the entry's description), its state as word and symbol ("Verbunden",
   "Noch nicht freigegeben", "Gerade nicht erreichbar", "Kein Zugang"), "Was
   darf ich hier?" and the one next step of its state. For the rights the
   area calls the connection's standard operation `describe_access` with the person's token exchanged for
   exactly that connection's audience (MCP `initialize`, then `tools/call`,
   two seconds, 256 KiB) and shows only the summary ("Lesen und schreiben",
   "Nur lesen", "Teils lesen und schreiben, teils nur lesen"). No id, pattern
   or name from the answer reaches the page, and nothing is kept, so a
   withdrawn right shows on the next load. An entry without `describe_access`,
   an answer outside the contract or a refused call reads "Keine
   Rechteauskunft verfügbar"; a refusal with `forbidden_or_not_found` or an
   empty answer reads "Kein Zugang" with the installation's contact and a
   prepared mail "Zugang anfragen" when the contact has a mail address. A
   token exchange the provider refuses with `forbidden_or_not_found` (no
   pairing `papaia-me -> <audience>` approved yet) reads "Noch nicht
   freigegeben": the connection is not asked, and the next step is the
   contact point (a prepared mail "Um Freigabe bitten" when it has a mail
   address). A connection that does not answer or is stopped reads "Gerade
   nicht erreichbar" with "Erneut prüfen". The page writes nothing; each
   connection checks rights on every request itself.

14. **Activity.** `/activity` shows the person's own writes and every read of
   the audit log with a person filter about her; the area keeps no list of its
   own. Writes come from each module's optional `data.activity` (contract 2,
   checked against the kit's schema `activity_response`; at most 100 entries,
   no values) as a table "Wann", "Wo", "Was", "Wer", "Kennung", newest first,
   filtered by module and by 7, 30 or 90 days; modules without `data.activity`
   are named in one sentence. Reads come from `papaia-audit`
   `GET /v1/me/reads` with a token for the audience `papaia-audit` and the
   area's client certificate: time, the role (never the auditor's name) and
   the period read, in the wording of governance GV-31. An answer with any
   other key or role is not shown. The person's own operations with effect
   write, send or delete through any module (also through the chat, Assistant
   or an add-on) come from `GET /v1/me/operations` of the same service with the
   same token and client (first page, at most 100): titled from the catalog
   entry and its operation, merged newest first, and left out where a module
   entry has the same `correlation_id`. Reads never appear. The answer is
   checked with the kit's `validate_person_page` (schema
   `person_operations_page`); an answer outside it or an unreachable
   service leaves the module entries and shows a note. A filter by module
   leaves these operations out. Settings: `ME_AUDIT_URL` (https only, for
   example `https://papaia-audit:8443`; without it the page says that audit
   reads cannot be shown here) and `ME_AUDIT_CLIENT_DIR` (the folder with
   `client.crt`, `client.key` and `ca.crt` as `papaia-ctl audit cert papaia-me`
   writes them; required with `ME_AUDIT_URL`, and its key also signs the
   hand-over of the area's audit rows to `prefs`).
   The page takes no other parameter than `module` and `days`; anything else
   answers 400.
15. **In meinem Namen (`/delegations`).** Flow and the assistant hold the
   delegations a person granted them; the area holds none. It asks each holder
   with the person's own token (`GET /api/v1/me/delegations` on the service of
   the holder's personal-settings entry, whatever base path that declares) and shows one row per purpose with its
   fixed sentence, "Erteilt am", "Zuletzt verwendet am" and "Gilt bis"; Flow's
   rows also show "Läuft ab am <Datum>, wenn ungenutzt". Every date is computed
   with the kit's `DelegationLifetime` from the installation's
   `delegations.idle_days` / `delegations.max_days` in the platform catalog,
   never from a number of the area or of the holder, so a changed setting
   changes the page without a code change. "Entziehen" shows a dialog first
   and then sends `DELETE /api/v1/me/delegations/<id>/<purpose>` to the holder,
   without a fresh sign-in; the receipt names the correlation id of the audit
   row, and the holder stops what runs in the person's name within 300 s.
   "Vollmacht erteilen" and "Erneuern" lead to the holder's grant page
   (`flow:delegation`, `assistant:delegation`) with
   `return_to=me:delegations:-`; the password is asked there, once.
   Below the delegations, "Dienste ohne Person" names, per connected system
   (catalog entry of kind `mcp` whose `identity` admits `service`), the
   modules whose clients (`azp`) may act there without a person: "<Modul>
   handelt nicht in Ihrem Namen." This is information only, with no control;
   the names are the titles of the catalog, never a client id, audience,
   address or scope (ME-14-A4).

16. **Connection registry (client only).** The connection registry
   (`papaia-connect`) is the one store of saved credentials. The area
   reads the signed-in person's accounts (label, target, services), mandates
   (account, service, start, last use, end) and uses (service, account, time)
   from `GET /api/v1/me/accounts`, `/api/v1/me/mandates` and
   `/api/v1/me/uses`, and ends a mandate with
   `DELETE /api/v1/me/mandates/<account>/<service>`. The address comes from
   the catalog entry `connect` only (kind `rest`, audience
   `papaia-connect`, persons admitted, https); without it nothing is
   called, not even the exchange. Every call uses the person's token exchanged
   for exactly `aud-papaia-connect` and mutual TLS with the area's client
   certificate and the platform CA: `ME_CONNECT_CA_FILE`,
   `ME_CONNECT_CERT_FILE` and `ME_CONNECT_KEY_FILE`, which the core
   mounts read-only while the profiles `me` and `connect` are both on;
   without them the registry is not called. Unknown fields of an answer are
   dropped, texts and lists are bounded, and the registry never returns
   credentials. Ending a mandate counts as done on 204 and on 404 and writes
   one `papaia.audit/1` row `end_mandate` with the correlation id (object: the
   mandate by account id; no label); every other answer is an error in the
   kit's error model and writes no row.

17. **Page "Zugangskonten" (`/integrations/connections`).** Shown only when
   the catalog has the entry `connect` and the area holds the three
   client files above (the pairing); otherwise the page answers "Nicht
   gefunden", and its card on "Meine Anbindungen" and its rows on "In meinem
   Namen" are absent, without an empty state. Per linked account: its name
   and target, and per module that may use it a row with "Erteilt am",
   "Zuletzt verwendet am", "Gilt bis" and "Erlaubnis beenden"; below, the
   last 20 uses (module, time, account). Modules are named by their display
   name in the catalog, an unknown one as "Ein anderes Modul der
   Installation"; the page shows no client id, audience, scope or host name.
   "Erlaubnis beenden" opens a dialog (pattern 5, focus on "Abbrechen", no
   fresh sign-in); the form posts with the form token to
   `/integrations/connections/<account>/<module>/end`, the area reads the
   person's accounts again and sends the end only for a delegation the
   registry lists as hers, and the registry checks the person of the token
   once more. After success the page shows "Erlaubnis beendet." with the
   correlation id of the audit row; after a failure it shows the kit's text
   for the registry's answer and keeps the row. "In meinem Namen" lists,
   under "Zugangskonten", each module that may use one of the person's
   linked accounts, linking to this page.

## Preference store `prefs`

The same image also runs the core service `prefs` (`python -m prefs`, port
8080, database `prefs-db`). It is the one source of a person's notification
channels, quiet hours, time zone, language, appearance and the welcome hints
seen per surface; the sign-in claims `locale` and `zoneinfo` are not.

| Field | Values | Default |
|---|---|---|
| `preferred_channel` | `chat_window`, `mail` | `PREFS_DEFAULT_CHANNEL` (`mail`) |
| `fallback_channel` | the other channel or `none`; never the preferred one | the other channel |
| `fallback_after` | minutes: 2, 5, 10, 30, 60 | 10 |
| `quiet_hours` | `{enabled, start: "HH:MM", end: "HH:MM", days: [mo, di, mi, do, fr, sa, so]}`; may run over midnight; start differs from end; at least one day when enabled | off, 20:00 to 07:00, every day |
| `time_zone` | IANA name | `PREFS_DEFAULT_TIME_ZONE` (`Europe/Berlin`) |
| `locale` | `de`, `en`, `browser` | `browser` |
| `appearance` | `light`, `dark`, `system` | `system` |
| `welcome_seen` | `{<surface>: "YYYY-MM-DDTHH:MM:SSZ"}` | `{}` |

- `GET /api/v1/preferences/me` returns every field of the caller with `etag`
  (also as `ETag`) and `updated_at`.
- `PUT /api/v1/preferences/me` takes a JSON object with some of the fields and
  `If-Match: "<etag>"`. Unknown fields, `sub`, `etag` and invalid values are
  refused with `400`; a changed record gives `412`. `welcome_seen` takes only
  the key of the writing surface (client `papaia-<surface>`); other keys stay.
- `PUT /api/v1/preferences/{sub}` is always refused (`403`): a person writes
  only their own record.
- `GET /api/v1/preferences/{sub}` answers only the service accounts
  `svc-assist-notify`, `svc-flow-notify` and `svc-studio-notify`, and only
  with the realm role `prefs-read`. The answer holds exactly
  `preferred_channel`, `fallback_channel`, `fallback_after`, `quiet_hours`
  and `time_zone` (defaults for a person who never saved), with
  `Cache-Control: private, max-age=300`: readers keep the values at most
  300 s. `fields=<name>,<name>` narrows the answer to some of these fields;
  any other name, including `locale`, `appearance` and `welcome_seen`, is
  refused with `403` (`forbidden_or_not_found`). A malformed `sub`, another
  query parameter or a repeated name gives `400`. A service account never
  reads `/me` and never writes.
- `/me` and every write need a person's token; the read above needs a service
  account's token. Every token must carry exactly the audience
  `papaia-prefs`, and its `azp` must be released for the effect by the allow
  list of the realm sync (`PREFS_AZP_ALLOWLIST_FILE`). Errors use the shared
  error envelope; answers to persons are never cached.
- Every refusal after the token check (also of a read) leaves one
  `papaia.audit/1` row with the caller's identity and the correlation id; the
  `sub` named in the path is not recorded. Allowed reads leave no row.

#### Channels switched off by the operator

`PREFS_DISABLED_CHANNELS` (comma-separated, empty by default) switches
`chat_window` or `mail` off for the whole installation, for example when the
platform has no mail relay or no assistant. An unknown or repeated name stops
the start. Only the operator changes it; no route of `prefs` does.

- `GET /api/v1/channels` answers a person and the notify service accounts
  (same rules as the read above: `svc-assist-notify`, `svc-flow-notify`,
  `svc-studio-notify` with `prefs-read`) with every channel and its state:
  `{"channel": "mail", "state": "disabled", "reason": "operator"}` or
  `{"channel": "chat_window", "state": "enabled"}`. A person's answer adds
  `effective_channel`; service accounts get the states only, with
  `Cache-Control: private, max-age=300`. The route takes no query parameters.
- The effective channel is the preferred channel when it is enabled, else the
  fallback channel when it is enabled, else `none` (messages appear only in
  the person's task and reminder lists). Readers in other modules apply the
  same rule to the preferences they read.
- A `PUT /api/v1/preferences/me` that sets `preferred_channel` or
  `fallback_channel` to a switched-off channel it did not hold before is
  refused with `422`, code `PK-INPUT-001`, contract code `channel_disabled`,
  and one audit row. A choice stored before the switch is kept, so other
  fields can still be saved.
- The page "Benachrichtigungen" shows a switched-off option greyed out with
  "Von der Verwaltung abgeschaltet."; if the stored preferred channel is off,
  a hint at the top names the effective channel.
- Recorded answers for readers in other modules are in
  `tests/recorded/channels/`; `tests/test_prefs_channels.py` replays them.

#### Test message by mail

`POST /api/v1/channels/mail/test` sends the person a test mail (page
"Benachrichtigungen", "Testnachricht senden"). `prefs` sends it through the
platform's mail relay only (`PREFS_SMTP_HOST`, `PREFS_SMTP_PORT`, default
`587`; plain SMTP inside the stack network, no login, no credential in
`prefs`) and never to a recipient's mail server directly.

- Only a person's token of the audience `papaia-prefs`; a service account is
  refused like on `/me`. The body is empty (an empty object is accepted); any
  field gives `422`. The recipient is the `email` claim of the token, and only
  when `email_verified` is `true`; otherwise `409` (`conflict`, contract code
  `email_not_verified`) and nothing is sent. The address never comes from the
  request.
- The mail is plain text in the person's language (`locale`, else
  `PREFS_LANG`): sender name `PREFS_INSTALLATION_NAME` (at most 60
  characters), envelope sender `PREFS_MAIL_FROM`, subject "Testnachricht von
  <Name der Installation>", first line "Dies ist eine Testnachricht von <Name
  der Installation>.", and the footer of the kit's notification mail with the
  reason sentence and the link `PREFS_NOTIFICATIONS_URL`. Quiet hours do not
  apply.
- With the relay set up but `PREFS_NOTIFICATIONS_URL` empty (Mein Bereich has
  no https address for the link), the mail channel is off: the channels answer
  names it `disabled` with the reason `no_address`, nobody can choose it and the
  test message by mail sends nothing.
- At most 3 calls per person and channel within 10 minutes, counted in
  `prefs-db` before anything else, so a restart does not reset the count and a
  refused or failed call counts too. The fourth answers `429` with
  `Retry-After` and sends nothing.
- Without `PREFS_SMTP_HOST`: `503` and nothing is sent. With mail switched off
  (`PREFS_DISABLED_CHANNELS`): `409`, contract code `channel_disabled`. A
  relay that refuses, is not there or does not answer within 10 s: `502`,
  nothing retried. A mail the relay accepted is sent: `202`.
- Every call leaves one `papaia.audit/1` row `channel.test` (effect `send`,
  `object_ref` channel `mail`) with the correlation id and the outcome
  (`error_code` `refused`, `rate_limited`, `unavailable` or `failed`; none when
  sent), never the address, the subject or the text.
- Every write attempt leaves one `papaia.audit/1` row with the correlation id,
  `sub` and the names of the changed fields, never their values. The rows go
  through the outbox in `prefs-db` to `papaia-audit` over mutual TLS
  (`PREFS_AUDIT_*`), with the writer `papaia-me/prefs`.

### Audit delivery

papaia Me is one audit source (`papaia-me`), and papaia-audit numbers the rows
of a source without gaps, so the source has exactly one outbox: `audit_outbox`
in `prefs-db`. `me-web` keeps no database and no volume. It hands the rows of
each request to `prefs` (`POST /internal/v1/audit/rows` at `ME_PREFS_URL`)
before the answer leaves, signed with the key of the `papaia-me` source
certificate in `ME_AUDIT_CLIENT_DIR`. `prefs` checks the signature against the
same certificate (`PREFS_AUDIT_CERT_FILE`), refuses unsigned, stale (more than
300 s) or repeated hand-overs and every row whose writer is not
`papaia-me/me-web`, and queues the rows in the same sequence as its own. The
hand-over is tried up to three times within the request; if `prefs` does not
take the rows, the request answers 503 and the log names the reason and the
correlation ids. Without `ME_AUDIT_CLIENT_DIR` the rows go to the log only and
the start logs one warning. `GET /readyz` of `prefs` reports the outbox depth
and the age of the oldest row.

### Page "Gedächtnis" (`/memory`)

The memory is the collection with role `memory` of a module of contract
version 2 (the assistant, collection `memory_entries`). The page reads it with
the person's token for that module and keeps nothing (MF-14):

- 50 entries per page from the module's pages (`limit`, `page_token`), "Weitere
  laden" as a plain link, and "Im Gedächtnis suchen" through the module's
  search (`q`, 2 to 64 characters; anything else is refused before the call).
- Each entry shows its text as plain text (escaped, line breaks kept, never
  rendered as markup), its label as the sentence of the display table ("Nur
  für Sie", "Nur solange Sie die Quelle sehen dürfen", "Für alle im Raum",
  "Darf überall verwendet werden"; an entry the module no longer lets change
  reads "Wird nicht mehr verwendet, …" and offers only "Löschen"), where and
  when it was remembered and its expiry. Pages carry `Cache-Control: no-store`.
- `/memory/{entry_id}` puts the entry first with the focus on it; an unknown or
  foreign id is "Nicht gefunden". `?edit=1` shows it as a form: the correction
  goes to the module with `If-Match` of the version shown and the form's
  `Idempotency-Key`. A change elsewhere in between writes nothing and shows the
  current wording; a refusal of the module (for example
  `ASSIST-MEMORY-BLOCKED-TOPIC`) is shown with its reason and the old wording
  stays. Success reads "Geändert." with "Rückgängig" where the module hands an
  `undo_token`.
- "Löschen" opens a dialog that names the entry by its first 120 characters
  with the focus on "Abbrechen"; it needs no fresh sign-in and ends with
  "Gelöscht. Kennung: <correlation id>".
- "Alles löschen" needs a sign-in of at most 300 seconds first, then the number
  of entries typed into the dialog; the call `delete_all` carries the
  collection's version, so an entry added in between asks again with the new
  number. The receipt reads "<n> Einträge gelöscht." with the time and the
  module's receipt id; the module's own `step_up_required` leads through the
  fresh sign-in.
- Each correction or deletion leaves one `papaia.audit/1` row (`me.update`,
  `me.delete`, `me.delete_all`) with the correlation id the module received,
  never the text. The navigation, the overview and "Meine Daten" lead here;
  the generic group page of the collection forwards to this page.

### Page "Gedächtnis" while the platform keeps it

While the core renders its service `papaia-memory` (core profile `memory`: a
declaration of contract version 2 in the registry and the catalog entry
`memory.me` with the audience `papaia-memory`), `/memory` is the page of that
service, and the list above is one part of it at `/memory/assistant`; the
addresses of its entries stay. Without the service, or with an older core, none
of the pages below exist and everything is as described above
([ADR 0007](docs/adr/0007-gedaechtnis-der-plattform.md)).

- `/memory` shows the answer of `GET /api/me/preview` line by line in its order,
  for the chat or the workplace (`?view=chat|work`), with the source of each
  line, "verbindlich" and what was left out for lack of room. An answer with one
  line outside its shape is refused as a whole: the page claims to show every
  line a model may get. A model with little room gets only part of them; the
  preview does not know a model's room, and the page says so.
- `/memory/mine` lists the person's entries (search, pages of 50); `new`,
  `{id}`, `{id}/delete` and `delete-all` add, change and delete.
  `/memory/proposals` keeps, changes or rejects what was learned. A suggestion
  that says an entry no longer holds names that entry and deletes it, with its
  history, only through a dialog (`/memory/proposals/{id}/remove`). A new or
  changed entry, a rejected suggestion that was about no entry and the settings
  can be taken back for 15 seconds; the service hands no undo token, so the area
  writes the previous values back with the version its own write left
  (`POST /memory/undo`). A deletion drops everything that could be taken back.
- `/memory/shared` shows the entries of the company and of the person's teams
  and takes suggestions; `/memory/teams/{team}` is for the people named to keep
  a team, with history, open suggestions and, where a second person has to
  approve, the changes that wait. The service finds the right again on every
  request; a team that may not be edited is "Nicht gefunden". The accounts
  behind a suggestion or a version are never shown.
- `/memory/settings` switches the memory and the learning. What the installation has
  switched off (`installation` of `GET /api/shared/mine`) is said there and at the
  suggestions; an answer without it says nothing. Export and erase run
  through "Meine Daten" (`/memory/export`, `/data/papaia-memory`).
- Every form carries one `Idempotency-Key` and keeps it when it is shown again,
  so a repeat after a lost answer writes nothing twice. A change carries
  `If-Match` with the version shown; after a 412 the page shows the current
  version beside the person's text. A refused text stays in the form with the
  reason in plain words, one text per `memory.topic.*`.
- A write that carries a text may take 20 seconds: the service lets a model
  check it first. Every other call is bounded by `ME_MODULE_TIMEOUT`.

### Page "Meine Dokumente" (`/documents`)

The person's own documents in her personal collection at the search server.
The page and its row under "Mein Bereich" exist only while the catalog has an
entry of kind `mcp` for persons that declares the operations
`add_personal_document`, `list_personal_documents`,
`export_personal_documents` and `delete_personal_document` (core profile
`rag`, entry `qdrant.collections`); otherwise `/documents` is "Nicht
gefunden" and nothing is called. Every call uses the person's token exchanged
for the entry's audience and sends the class of its operation from the catalog
as `X-Papaia-Route-Class`; no call names a person or a collection, and the
tools that take a subject (`export_personal_data`, `erase_personal_data`) are
never called. A refused exchange (pairing `papaia-me -> <audience>` not yet
approved) reads "noch nicht freigegeben", not "nicht erreichbar".

- The list shows per document its title, file name, size and day added, with
  the data class of the collection and who can see the documents.
- "In Ihren Dokumenten suchen" (`POST /documents/search`) exists only while the
  entry also declares `search_personal_documents`; the rest of the page does not
  depend on it. The search server compares meanings, so it answers with the
  nearest passages (at most 10) even when none fits; the page says so, groups
  them by document and shortens each to 2000 characters. The fence around stored
  text is taken off and the text is shown escaped. The query is at most 500
  characters, comes in the body of the request, and appears in no address, log
  or audit row.
- "Dokument hinzufügen" takes one file of at most 1,000,000 bytes and an
  optional title. The size is checked from `Content-Length` before the form is
  read and stays below the form parser's in-memory bound, so the file never
  reaches a disk of `me-web`. A text file (`.txt`, `.md`, UTF-8) is read by Me
  and sent as `text`. PDF, DOCX and ODT files are taken only when the catalog
  declares a `file` property for `add_personal_document` (feature detection;
  only the media types it lists): Me checks the type by suffix and magic bytes
  (`%PDF-`; a ZIP with `word/document.xml`; a ZIP whose `mimetype` names ODT)
  and sends the file unchanged as `file: {name, content_base64, media_type}`;
  the search server extracts the text. Without the declaration these formats
  are refused as before. Refusals of the server (`no_text`,
  `unsupported_file`, `file_too_large`, `extraction_unavailable`,
  `extraction_failed`) are explained on the page and are the row's
  `error_code`. The form's own id is the document id: sending the same form twice replaces the
  document. "Rückgängig" deletes it again within the kit's window.
- "Löschen" opens a dialog that names the document by its title (pattern 5).
- "Alle exportieren" needs a sign-in of at most 300 seconds and delivers one
  JSON file (`papaia-me.personal-documents/1`) with every text, read one
  document per call and bounded by `ME_EXPORT_MAX_BYTES`; nothing is kept.
- Adding and deleting write one `papaia.audit/1` row each
  (`add_personal_document`, `delete_personal_document`, target: the catalog
  entry) with the correlation id the server receives too; never a title, a
  file name or a text.

### Page "Erinnerungen" (`/reminders`)

The reminders are the collection with role `reminders` of a module of contract
version 2 (the assistant, collection `reminders`). The page reads all of them
with the person's token for that module, in pages of 100, and keeps nothing
(MF-15):

- Three groups after the display table of states (`src/app/core/reminder_states.py`):
  "Geplant" (`geplant`, `verschoben`, `angehalten` with a warning and
  "Vollmacht erneuern" leading to `/delegations`), "Wartet auf Ihre
  Bestätigung" (`faellig`, `zugestellt`) and the folded "Erledigt oder
  abgesagt" (`bestaetigt`, `abgesagt`, `verfallen`). A state outside the table
  is shown under "Geplant" with "Zustand unbekannt. Öffnen Sie die Erinnerung
  in Assistant." and logged as `me.unknown_state`, without content.
- Each card shows the text as plain text, "Kommt am <Wochentag, Datum, Zeit>"
  in the reminder's own time zone with the weekday as its own element (pattern
  9 of the kit, kind `reminder`), the repetition ("Jeden Montag"), and after
  delivery "Zugestellt am … über <Kanal>" and "Verspätet zugestellt; fällig war
  …". A reminder on arrival shows "Bei Eingang im Archiv" instead of a time.
- The actions are the ones of the table that the module also allows on the
  item: "Ändern" (`update`), "Absagen" (`end`, a pattern 4 dialog that names
  the reminder and, for a repeating one, says "Alle künftigen Termine werden
  abgesagt."), "Erledigt" (`end`), "In einer Stunde erneut" and
  "Wiederherstellen" (`renew`). Every write carries `If-Match` of the version
  shown and an `Idempotency-Key`; a change elsewhere in between writes nothing.
- `/reminders/{reminder_id}` puts the reminder first with the focus on it and
  its group open; `?edit=1` shows it as a form. A foreign, deleted or
  malformed id answers 404 with "Diese Erinnerung gibt es nicht mehr." alike.
- "Neue Erinnerung" (`/reminders/new`) creates a reminder without any language
  model: text, date and time or one of "In 1 Stunde", "Morgen 9:00", "Nächster
  Montag 9:00", and a repetition (none, daily, working days, weekly on chosen
  days, monthly on a day). "Zeitpunkt prüfen" shows "Das ist <Wochentag,
  Datum, Zeit>." and sends nothing; "Anlegen" sends text, `due` as wall-clock
  time in `ME_DEFAULT_TIME_ZONE` and `repeat` in the contract's shapes. Every
  field is checked before the call; the module checks again.
- Each write leaves one `papaia.audit/1` row (`me.create`, `me.update`,
  `me.end`, `me.renew`) with the correlation id the module received, never
  the text. Pages carry `Cache-Control: no-store`. The navigation leads here;
  the generic group page of the collection forwards to this page.

### Page "Benachrichtigungen" (`/notifications`)

The area shows the five notification fields of `prefs` as one group with one
"Speichern" (MF-12): preferred channel, fallback channel, the minutes until the
fallback, quiet hours with days and the time zone (as "Ort (Name)", for example
"Berlin (Mitteleuropäische Zeit)"). It reads and writes them with the person's
token of the audience `papaia-prefs` at `ME_PREFS_URL` (default
`http://prefs:8080`; under the `kritis` profile only an `https` address is
called) and keeps no copy.

- The form is checked with the store's own rules before anything is sent: a
  fallback other than the preferred channel, at least one day when quiet hours
  are on, start different from end, the offered minutes and an IANA zone.
  Unknown or repeated form fields are refused with `400`.
- "Nach oben" and "Nach unten" in the list "Reihenfolge" swap preferred and
  fallback channel without saving (no script needed).
- A save sends the five fields with `If-Match` of the version the form showed;
  a change elsewhere in between (`412`) shows the current values. Success
  reads "Gespeichert. Gilt in allen Modulen spätestens in 5 Minuten." with
  "Rückgängig" for the kit's window, which writes the previous values back.
- Every write leaves one `papaia.audit/1` row `me.write` with
  `catalog_id: prefs` and the correlation id sent to `prefs`, never a value.
- While `prefs` does not answer, the page shows the stopped state and saving is
  closed. Delivery is not part of this page.
- Below the form, "Testnachricht über <Kanal> senden" for each available
  channel: mail when `GET /api/v1/channels` reports it enabled, the chat window
  when it is enabled and the platform catalog has a running entry `assist.me`.
  Each button is a plain form post with the form token. The area sends
  nothing itself: mail goes to `POST /api/v1/channels/mail/test` of `prefs`
  with the person's token, the chat window to `POST
  /api/v1/channels/chat_window/test` of the assistant at the service and port
  of `assist.me`, with a token of that entry's audience from the token
  exchange. The receipt "Testnachricht gesendet. Sie sollte innerhalb einer
  Minute ankommen." (`role="status"`), the limit text (`429`) or the error
  ("… weil der Mail-Ausgang nicht antwortet." or "… weil Assistant nicht
  antwortet.", with the correlation id) stands at that channel. Each use
  leaves one `papaia.audit/1` row `channel.test` with the channel and the
  outcome, never content.

## Installation, upgrade and backup

papaia Me 0.1.0 is the first release; there is no earlier release to upgrade
from. Me is not installed on its own: it runs as the core profile `me` of the
Fidonis AI Plattform, from one image pinned by version and digest in the core's
compose file. The core README describes how to enable, address, disable,
upgrade and back up the profile:
[Mein Bereich (`me`) in the core README](https://github.com/Fidonis/papaia/blob/main/README.md#mein-bereich-me).
In short: add `me` to `COMPOSE_PROFILES` in the root `.env` of the
configuration directory, run the core's `setup` once so it derives the address
`me.<domain>` and the generated secrets, then start the core. The settings of
the image are listed in [`.env.example`](.env.example) and
[`src/app/env-contract.json`](src/app/env-contract.json).

`me-web` keeps no state: sessions live in the memory of its one instance, so
every restart, upgrade or restore signs every person out, and no preference
is lost. Run exactly one instance of `me-web` and of `prefs`.

- `prefs` creates and upgrades the schema of `prefs-db` itself when it
  starts, before it answers: numbered migrations, each applied once in one
  transaction and recorded in `prefs_schema`. A database created
  before schema versioning (by development builds before this first release,
  without `prefs_schema`) is taken over with its rows; a failing step leaves the
  database unchanged and `prefs` does not start; a database written by a newer
  release is refused.
- `docker/me/backup.yaml` declares what is saved: nothing of `me-web`, the
  rendered registry in the configuration folder (rendered again after a
  restore) and `prefs-db` as a logical dump (`pg_dump --format=custom` in the
  database container, loaded with `pg_restore --single-transaction`, then
  `prefs` restarts). `make check-backup` (part of `make lint`) checks the
  declaration against the compose file; `make backup-check PROJECT= PORT=`
  runs the dump and the load against PostgreSQL (`PORT=0` lets Docker choose
  the loopback port; CI runs it this way on every push).
- Operations guide (German):
  [docs/betrieb-installation-upgrade-sicherung.md](docs/betrieb-installation-upgrade-sicherung.md).

## Data protection and codetermination

[`docs/privacy/mein-bereich.md`](docs/privacy/mein-bereich.md) (German) is the
area's file of the platform's data protection package: what the area shows,
who can see what, what is logged and what is locked, each statement with the
acceptance criterion that proves it, plus the records of processing of `prefs`,
the ways to exercise the rights of Art. 15 to 21 GDPR and the statement for
codetermination. The core ships it as `mein-bereich.md` in its package;
this repository keeps no package of its own. The review sheet
[`docs/privacy/pruefbogen.md`](docs/privacy/pruefbogen.md) is filled in by the
two named reviewers (works council and data protection officer) at the
operator. `tests/test_privacy_docs.py` checks the links and compares the
logged operations, the fields and readers of `prefs`, the volume and the
fresh sign-in window with the code, so the document fails the build when it
falls behind.

## Glossary

| Term | Meaning |
|---|---|
| area | this module, papaia Me |
| module | a platform service that keeps personal settings (e.g. papaia Flow) |
| registry | the read-only list of declarations of all modules |
| declaration | groups and fields a module offers, with types and bounds |
| runtime offer | options and bounds a module sends with its values; may only narrow |
| group | settings saved together, with one version (`etag`) |
| collection | a group of entries with create, end and renew (e.g. deputies) |
| fresh sign-in | sign-in with `prompt=login` and `max_age=300`, asked for before a sensitive write or export |
| Meine Daten | categories per module with count, purpose, retention and deletion route, and the ZIP export (`index.json`, one `<module>.json` per module, `LIESMICH.txt`) |
| In meinem Namen | the delegations Flow and the assistant hold for the person, with revocation |
| deletion route | per category `self` (deleted in "Meine Daten" after a fresh sign-in, with the module's receipt), `request` (registered in the module, prepared text for the data protection contact) or `none` (kept for the stated period; a module with every category `none` keeps business records the person edits in the module itself, so the area offers no request for correction or deletion there); without a route in the module the request is only guided and the area sends nothing |
| connection | a catalog entry of kind `mcp` for persons ("Anbindung"), shown under "Meine Anbindungen" |

## Development

```
make bootstrap   # uv sync --locked
make lint test   # every check; tests run against stand-ins only
make image       # ghcr.io/fidonis/papaia-me:<version>, local only; listens on 8000
make image-scan  # fails on fixable HIGH and CRITICAL findings of that image
make image-check # byte code of that image is hash-based; me-web and prefs start
make image-repro # two cold builds of HEAD, both platforms, must give one index digest
```

The version is set in `pyproject.toml` only. A tag `vX.Y.Z` publishes the
signed multi-arch image with SBOM; nothing else publishes. Release steps and
how to check a published image: [docs/release.md](docs/release.md).

The tests use a stand-in sign-in service and stand-in modules in process
(`tests/standins/`); no stack is needed. The tests of `prefs` run on SQLite;
with `PREFS_TEST_POSTGRES=<host>:<port>` and `PREFS_TEST_POSTGRES_PASSWORD`
(database and user `prefs`) they also run against PostgreSQL;
`make test-postgres` runs them this way and fails on a single skipped test. The kit is
vendored under `vendor/papaia-kit/<version>/` (0.6.0, MIT) with its digests,
source commit and `SOURCE_DATE_EPOCH` in `kit.lock`; they equal the kit's release
build record, and `tests/test_kit_lock.py` pins them, since a build of the same
version from another commit differs only there. Every page carries
`<meta name="papaia-kit">` with that version. The recorded answers of the other
modules are copies under `tests/golden/<module>/`, each pinned by digest and
source commit in the file `PIN` there; `make lint` fails when a copy differs
from its pin or when the copies of one module come from more than one commit
(`make check-golden FLOW=<checkout>` also reads the pinned commits). The core's
decision record for the area (papaia ADR 0020) is pinned the same way under
`tests/golden/core/`; `make check-contract` checks that it, the manifests of
Flow and Assist and the docs of this repository name one contract generation
and one decision record
([docs/vertragsannahmen.md](docs/vertragsannahmen.md)). The files of the
export are described in `docs/schemas/`.
[docs/traceability.md](docs/traceability.md) names, for every MUSS criterion,
the tests that prove it and the passing runs of the release candidate: the
module CI run and the cases of the joint run of core, Me and Connect;
`make check-traceability` (part of `make lint`) fails on a row without a run.
`.github/branch-rules.yml` holds the rules of `main` and the release branches
(pull request or merge queue, squash, every CI job required), applied by the
repository settings.

CI runs `make lint` (wording, licenses, base images, one version, pinned recordings,
scan exceptions, ruff, mypy, yamllint, shellcheck, hadolint), `make test`, the
PostgreSQL job (`make test-postgres` against a `postgres:18.3` service with the
digest of `docker/me/compose.yaml`, then `make backup-check PORT=0`), the image
build with an image scan (`make image-scan-fixture` must find the known
findings of an old fixture image, `make image-scan` must find no fixable HIGH
or CRITICAL finding in the built image), a secret scan of the full history
(`make secrets`), a vulnerability scan of `uv.lock` (`make vulns`) and, on pull
requests, the sign-off, commit and title checks. The scanner image is pinned by
version and digest in the `Makefile` (`SCAN_IMAGE`); an exception goes into
`docker/me/scan-exceptions.yaml` with the advisory, the reason and an expiry at
most a year ahead, and `make lint` fails once it has expired. Settings are read from the
environment, see [`.env.example`](.env.example).

### Wiring into the platform

- **Variables.** Every variable the image reads is listed once, per service,
  in [`src/app/env-contract.json`](src/app/env-contract.json) (format
  `papaia.env-contract/1`: name, aliases, required, format, default); the image
  carries it at `/app/env-contract.json`. `make check-env-contract` (part of
  `make lint`) passes only when the compose files and `.env.example` set no
  variable the image ignores and miss no required one. The core profile runs
  the same script against its files with the contract of its pinned image:
  `python scripts/check_env_contract.py --contract <file> --compose <compose file>
  --env-example <file>`. At start `me-web` and `prefs` name every variable of
  the platform's prefixes they are given but do not read (name only, never the
  value); a missing required one ends the start with one line naming it.
  `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`) sets the log level.
- **One address.** The address of the area comes from the catalog entry `me`
  (`platform/services.json`); `ME_PUBLIC_URL` is only for operation without a
  catalog. When both are set and differ, the start log says so once.
- **The way back.** Every page takes `?from=<module>:<target>:<key>` and turns
  it into the breadcrumb "Zurück zu <Modul>" with the kit's `resolve_from`
  against the catalog: never an address, and anything that does not resolve is
  dropped without a word. The value is passed on through the sign-in, the
  forms of a page, the confirmation dialogs and the page after saving; the
  person stays in the area. A calling module that is stopped gets no link.
  `/me` (the kit's account menu entry while no catalog is there) leads to the
  overview.
- **No host port.** No service of `docker/me/compose.yaml` publishes a port;
  in an installation `me-web` is reached through the edge proxy only. For a
  check on one machine add `docker/me/compose.direct-port.yaml` (loopback only).

### Accessibility and small screens

The target is WCAG 2.1 AA through the kit's frame, patterns and stylesheet;
the area adds no stylesheet, no inline style and no class the kit does not
define, so the layout at 320 px width and at 200 % zoom is the kit's.
Every page works without script: actions are forms, confirmations are pages
of their own, the order of channels changes with "up" and "down" buttons. After
saving or after an error the focus is on the message (`role="status"`, or
`role="alert"` for errors); messages stay until the next page.

`tests/test_a11y.py` and `tests/test_a11y_baseline.py` check, against
stand-ins: the structure of every page type (skip link first, one `main`,
named `nav`, one `h1`, no skipped heading level, `lang`, the title
"<page> – Mein Bereich – <installation>"), a keyboard walkthrough of the
leitweg of `ui/pages.yaml` through the tab order of the real pages, required
fields, messages, focus outline and reduced motion of the kit's stylesheet.
The browser audit (axe, both themes) and the reflow at 320 px run with the
kit's `pk-audit` and `pk-conform` against a running area. Violations of the
levels "moderate" and "minor" that may pass for now are listed with a ticket
in `ui/a11y-known.yaml`; "critical" and "serious" always block. The list is
empty.

The design check of the kit (`pk-conform --design`: fonts, spacing scale,
target gaps, primary actions, line length, reflow and axe) runs on the
overview, "Meine Daten" (`/data`), the search, the help, the settings pages
`/groups/platform` and `/notifications`, and the entry lists `/memory`,
`/reminders`, `/delegations` and `/integrations` with data, together with the
dialogs to delete a memory entry, call off a reminder and revoke a delegation,
in both themes at 1440, 390
and 320 px. The design server gives Anna memory entries, reminders, two
connections and a delegation at Flow and at the assistant (synthetic). After it
`scripts/design/memory-walk.mjs` goes through the memory pages with the keyboard
at 320 px, once without script, and checks the focus after each answer.
`make design` installs the kit's tool into `.pk/`
(`scripts/design-tools.sh`: the kit's npm package vendored next to the wheel,
checked against its SHA-256 in `kit.lock`, with `playwright-core` and
`axe-core` in the versions the kit pins, locked in
`scripts/design/package-lock.json`, and a Chromium for `playwright-core`),
serves the area with the stand-ins of the tests on `127.0.0.1`
(`tests/design_serve.py`, Anna signed in), runs `pk-conform --design` with the
contract files of the installed kit wheel and lets `scripts/check_design.py`
decide: a design finding passes only when `ui/design-known.yaml` lists it with
the ticket of the page rebuild that removes it, and an entry that matches
nothing fails as stale. CI runs the same check in the job `design`, which
needs no repository secret.

Pages render with the kit's Jinja2 macros available
(`{% import "pk/components.html" as pk with context %}`,
`papaia_kit.ui.extend_environment`); the area's own templates come first.

### Suites against a running stack

`tests/acceptance/` holds two suites that take only addresses and test persons,
so they run against any stack; `make test` runs them against stand-ins only.
Both end with passed or failed (exit code 0 or 1, `JUNIT=<file>` writes JUnit
XML) and print no token, password or value.

- **Module conformance** (also for module authors): checks one running module
  API against its declaration. It reads every declared group and checks each
  operation in its contract form, including the refusal of an old version
  (412) and of a missing one (428), the field error (422) and the fresh
  sign-in (403 `step_up_required`); version 2 answers are held to the kit's
  schema. The test person needs one active entry in every collection with item
  operations.

  ```
  PAPAIA_ME_TOKEN=<token for the module, sign-in under 300 s> \
  PAPAIA_ME_STALE_TOKEN=<token of the same person, sign-in older than 300 s> \
  make conformance URL=https://flow-api:8444/api/v1/me/settings DECLARATION=papaia-app.yaml
  ```

- **The area in a stack:** signs each test person in at the realm's sign-in
  page, opens the overview and every group it links to, saves each settings
  group with the values shown, exports all data and signs out, using only the
  links and forms of the pages (no scripts).

  ```
  PAPAIA_ME_PASSWORD_ANNA=<password> make acceptance ME=https://me.papaia.localhost PERSONS="anna"
  ```

## License

MIT, see [LICENSE](LICENSE). Names and marks: [TRADEMARK.md](TRADEMARK.md).
Dependencies: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
