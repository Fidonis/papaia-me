# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
semantic versioning.

## [Unreleased]

### Added

- **Entries of a module can be changed here.** The form of an entry asks for the fields the module
  sends with that entry, and sends only what changed. In a group that is marked sensitive, a single
  yes/no field that stands on "no" is one button with the field's name; the contract has no word yet
  with which a module could ask for that elsewhere. A field with an order is shown, not asked for.
- **The page of a module shows all its groups** below one another, with their forms and entries, and
  every step leads back there. An empty list nobody can add to is left out. "Stand neu laden" shows
  what changed meanwhile.
- **"In meinem Namen" shows what every module may do for the person.** Until now only Flow and the
  assistant stood there. A module that keeps such authorisations in a collection with the role
  `delegation` now has its own section, where the person takes each one back, and "Vollmacht
  erteilen" leads to the page of that very module, as the platform catalog names it. Without such a
  page in the catalog there is no button. Who stands in for the person (a collection with a field
  for a person, as in Flow) stays where it was.
- **A module can lead the person to one of its own pages.** A read-only text that is an address of
  the module itself is a button with the name of its field. The address has to be `https` and match
  scheme, host and port of the module in the platform catalog; any other one stays text.
- "Konto" shows the id of the account, which administrators ask for.

### Changed

- "Beenden" and "Löschen" stand at an entry as buttons, no longer in the menu "…".
- A sign-in that comes between a person and a step on an entry leads to the dialog of exactly that
  entry for "Beenden" and "Löschen", and to the group for every other step. The page says once that
  the sign-in is confirmed and the step is still to be taken. Nothing is carried out by itself.
- The session goes on when the area renews its token. Keycloak sends no ID token with a renewal once
  a token was exchanged for a module; that is allowed, and the area took it for the end of the
  session, after about three and a half minutes. Who the session belongs to is now read from the
  new access token then, with the same checks. The time of the sign-in stays the one of the last
  password. The log names the reason when a session ends.
- When the sign-in service cannot be reached while the area renews its token, the session is kept and
  the next page asks again. What needs the service is shown as not reachable until then. The session
  can still end, for example when the answer to a renewal was lost on the way. A renewal the service
  refuses ends it as before.
- Signing out uses the internal address of the sign-in service. When the service does not confirm it,
  the page says so and offers to sign out there. For those who run it: without `ME_OIDC_LOGOUT_URL` the address is the
  one of `ME_OIDC_INTERNAL_ISSUER`, else of the realm of `OIDC_TOKEN_URL`, else of the issuer. The log
  warns once when it does not answer within a few minutes after the start.
- "Löschen" at an entry of a group that is marked sensitive asks for the fresh sign-in first, when the
  last one is too old. The dialog comes after it, and one confirmation is enough. "Beenden" leaves it
  to the module whether it asks.
- "Anmeldung bestätigt" stands there only when the person was asked to sign in, and not when the
  sign-in of the platform was still open and answered for her.
- The dialog before "Beenden" and "Löschen" shows every field of the entry in full, below its
  buttons, so that the question stays in sight with a long entry too.
- **The person reads why a module refused.** The contract has `detail` for it (version 2), and it was
  ignored. It now stands above the form, as plain text, and what was typed stays. A module that gives
  no reason is shown as before. Every request carries `Accept-Language` with the language of the page,
  so a module can write its reason in it.
- **For those who maintain a module for "Mein Bereich".** Nothing has to be changed in a module that
  keeps to the contract. What you will see:
  - Send every version (`etag`) in quotes, as the contract says: `"a-3"`, not `a-3`. Without quotes
    it counts as none. A group of settings is then shown without values and cannot be saved, and
    an entry has neither a form nor a button.
  - A collection that declares `update` gets a form for its entries for the first time. It asks for
    the editable fields you send with the entry and sends only what changed. Who does not want that
    for an entry leaves `update` out of the entry's `operations`.
  - The page of your module shows all its groups without a role, no longer only links to them.
  - A field with `editable: false` is text, never an input, and is not sent back.
  - A new entry in a group marked `sensitive` asks for a fresh sign-in before the form, not after.
  - Deleting an entry of a group marked `sensitive` always asks for a fresh sign-in first, also where
    the module does not demand one.
  - A group you leave out of the answer for a person is not shown to her, and the log of "Mein
    Bereich" names it (`me.group_left_out`).
- Entries show moments in the time zone the person chose under "Benachrichtigungen" or "Sprache und
  Erscheinungsbild". In the hour that occurs twice when the clocks go back, the offset stands with
  the time, or the module's own time with its zone where nobody can tell which of the two is meant.
- Entries show days and moments in the person's format and yes/no as "Ja" and "Nein"; a moment was
  left out before. An empty list shows the sentence the module declares for it.

### Fixed

- **After a refused value the form stands on the entry as it is now.** A module may change an entry
  when it refuses a value, for example count an attempt. The form came back with the old state, and
  the next try was refused as changed elsewhere. What the person typed is still there. If the field
  she typed in was changed elsewhere, nothing is sent and the page says so.
- **Every time is told in the time zone the person stored,** else in the one of the installation. The
  overview, "Aktivität", the authorisations of Flow and the assistant, the memory, the documents,
  linked accounts, receipts and the day in a request text used Europe/Berlin for everybody, and a
  new reminder took the zone of the installation. In the hour that occurs twice, the offset stands
  with the time.
- **A time beyond the calendar stops no page.** `0001-01-01` and `9999-12-31` stand for "no date" and
  "no end" in some services. The documents, the overview and "Aktivität" show the plain day or
  nothing. An authorisation whose end lies beyond it stays on "In meinem Namen", valid until
  31.12.9999, and can be ended.
- **Nothing speaks of a sign-in that did not take place.** When a module asked for a fresh sign-in
  for a step and the person cancelled it, the next visit said "Anmeldung bestätigt" all the same.
  The sentence comes only after the sign-in now. What was typed into settings is still there, with
  "Nichts wurde gespeichert.".
- **An arrow in the form for a new entry only moves.** For a field with an order it created the entry
  before; now the form comes back with the new order, as in the settings.
- **An entry without a version offers no step.** The module refuses a step without the version of
  the entry, so the area shows neither a form nor a button for it.
- **Modules stay reachable after a password entry elsewhere.** When a person had confirmed
  herself to another module in the same browser, for example to give a delegation, the area
  called modules "gerade nicht erreichbar" for up to four minutes, and with them the pages for
  export and deletion. It now renews its own token once and asks again.
- **Links into the area and the fresh sign-in work behind a proxy that blocks common exploits.**
  The bundled proxy of papAIa answered 403 to a link to a settings page of a module while the
  person was not signed in, and to the fresh sign-in a module asks for on such a page. The address
  to return to is handed over with its slashes encoded.
- **A step on an entry counts for the version the person saw.** Ending, deleting or renewing an
  entry of a module, deleting an entry of the assistant's memory and calling off a reminder sent
  the version the area had just read. If the entry had changed since the page was shown, the step
  went through all the same. It is refused now, and the current version is shown. What is no version
  for a header (quoted, visible ASCII) is never sent to a module, neither for an entry nor for the
  settings of a group; a letter like `é` ended in an error 500 there.
- **Settings count for the version the person saw, too.** A form of settings that came without a
  usable version was saved over whatever stood there. It is treated like a change made elsewhere
  now: nothing is saved and the current values are shown. This holds for the groups of the modules,
  for "Benachrichtigungen" and for language and appearance, and for an undo on these pages. A module
  has to send the version of a group in quotes, as the contract says (`"a-3"`, not `a-3`); without
  them the version counts as none and the group shows no values.
- **Entries of a module offer what the module names.** A field that is not editable no longer stands
  in the form for a new entry, where a value typed into it was dropped without a word; in a settings
  group it is shown as text. Renewing no longer needs a date field, and an entry that ended can be
  deleted when the module offers it.
- **The fresh sign-in comes before the form.** For a new entry of a sensitive group the area asks for
  it first. After a fresh sign-in for a step on an entry, the form for a new entry no longer holds
  what was sent with the step.
- **A group that a module leaves out for a person is shown nowhere** (#108), neither on the overview
  nor in the navigation or the search; its page answers "Nicht gefunden". The log names it
  (`me.group_left_out`).

## [0.5.0] - 2026-12-29

The personal area for papAIa core 1.16.0: the page "Gedächtnis" for the memory
the platform keeps, a search in "Meine Dokumente", and the look of papaia-kit
0.6.0.

**Before the upgrade**

- **Core version.** The pages of the platform's memory exist only while the core
  runs its profile `memory` (core 1.16.0). Without it `/memory` stays the page of
  the memory of papaia Assistant, and the rest of the area is as before.
- **No new pairing for the memory.** The core sets the token exchange of
  `papaia-me` for `papaia-memory` itself.
- **Search in the documents.** It appears where the catalog declares
  `search_personal_documents` at the search server (core profile `rag`) and uses
  the pairing `papaia-me -> mcp-qdrant` that the page already has, with the
  effect `r`.
- **Together with the other modules.** Kit 0.6.0 is a visual release:
  papaia-manager 1.14.0, papaia-work 0.6.0 and this release go together.
- No setting is new. No migration runs in `prefs-db`; a restart signs every
  person out, as with every upgrade.

### Added

- **The memory of the platform** (Fidonis/papaia#913): with the core profile `memory`, the page
  "Gedächtnis" shows a person what the models know about her, in the order they read it: her own
  entries, suggestions from conversations, and what her teams and the company keep. She adds,
  corrects and deletes her own entries, decides on suggestions and switches the memory, the
  learning and single modules off. Named editors keep the entries of their team here. ADR 0007.
  A suggestion that says an entry no longer holds names that entry and deletes it, with its earlier
  versions, only after a confirmation.
  A statement that something speaks against is marked before an editor takes it over.
- A person sees what waits from her for the company and her teams without anybody else seeing it,
  takes single statements back or steps out.
- The entries are part of "Meine Daten": export, and deletion after a fresh sign-in. The export
  of the memory also holds what waits from the person for the company and her teams.
- **Search in "Meine Dokumente"** (#106). A person searches her own documents in her own words
  and sees the nearest passages, at most ten, by document and with the day each document was
  added. The search server compares meanings and answers even when nothing fits; the page says
  so. The query and the passages appear in no address, log or audit row.

### Changed

- **Kit 0.6.0.** The area binds papaia-kit 0.6.0 in place of 0.4.0 (wheel and npm package
  under `vendor/papaia-kit/0.6.0/`, digests in `kit.lock`).
  Where the sidebar scrolls in a low window, a band at its edge shows that more
  entries lie beyond it.
- "Meine Dokumente" says that a chat finds these documents only when its models are released
  for the data class of the collection.
- "Vollmachten" names what the delegation for functions of papaia Assistant 0.2.0 covers, as its
  grant page does: functions and workflows in the chat, and the check of links in reminders.

### Fixed

- "In meinem Namen" shows and withdraws the delegation of papaia Assistant again. The area
  looked for it beside the assistant's settings of contract version 2, where it is not served,
  and called the assistant unreachable.
- "Gedächtnis" lists an entry again that papaia Assistant no longer uses because its source is
  closed to the person, and deletes it. The area took it for an ended entry and left it out.
- A document text with the line separators U+2028, U+2029 or U+0085 no longer makes an answer
  of the search server unreadable; the export of the documents was affected too.
- Where the data class of the documents is above the class the way to the search server allows,
  the page names that reason.

## [0.4.0] - 2026-12-23

The personal area for papAIa core 1.15.0: the page "Meine Dokumente", on which
a person adds, lists, exports and deletes the documents of her own collection
at the search server.

**Before the upgrade**

- **Core version.** The page appears only while the catalog declares the
  personal operations of the search server (`add_personal_document`,
  `list_personal_documents`, `export_personal_documents`,
  `delete_personal_document`, core profile `rag`). Without them it does not
  exist, nothing is called and the rest of the area is as before.
- **Pairing.** The pairing `papaia-me -> mcp-qdrant` with the effects `r`, `w`
  and `d` has to be confirmed; until then the page says that it is not released
  yet.
- **PDF, DOCX and ODT.** These need qdrant-mcp-rbac 0.7.0 or later with
  `RBAC_EXTRACT_URL` set and a declaration of `add_personal_document` with the
  property `file`; otherwise the page takes TXT and Markdown only.
- papaia-kit stays at 0.4.0 and no setting is new. No migration runs in
  `prefs-db`; a restart signs every person out, as with every upgrade.

### Added

- **"Meine Dokumente".** A person adds a text file (TXT or Markdown, at most
  1,000 KB), sees her documents with their data class, deletes one after a
  confirmation and exports all of them after a fresh sign-in. Every call carries
  her own token; no call names a person or a collection, and the area keeps
  nothing of a file (#99).
- **PDF, DOCX and ODT.** Where the search server takes files, the area checks
  type and size and hands the file over unchanged; the server extracts its text
  (#101).

## [0.3.0] - 2026-12-17

The personal area of papAIa core 1.14.0: tiles for every surface of the
catalog, guidance on every page, the person's own operations in "Aktivität",
the tasks of add-ons in "Meine Aufgaben", connections and data as compact
lists, and one look, language and sidebar with the manager and the workplace.

**Before the upgrade**

- **Core version.** 0.3.0 is for papAIa core 1.14.0, whose release pins it.
  With an earlier core the area starts, but papaia-audit does not answer the
  person's own operations ("Aktivität" then shows the module entries and a
  note), the area is not joined to the network of an add-on whose tasks it
  reads, and `ME_COOKIE_DOMAIN` is not set.
- **Cookie domain.** `ME_COOKIE_DOMAIN` is new; the core sets it to the
  domain its setup derives (`PAPAIA_COOKIE_DOMAIN`). Where it is set by hand,
  it must be the host of `ME_PUBLIC_URL` or a domain above it, else the area
  does not start and names the variable. Empty, language, appearance and
  sidebar stay with the area's own host as before.
- **Tasks of add-ons.** An add-on that serves the task routes becomes a
  source of "Meine Aufgaben" once the pairing `papaia-me -> <its audience>`
  (effect `r`) is confirmed. Until then the list says that this source cannot
  be reached.
- **Together with the other modules.** Kit 0.4.0 is a visual release:
  papaia-manager 1.12.0, papaia-work 0.4.0 and this release go together.
- No migration runs in `prefs-db`; a restart signs every person out, as with
  every upgrade.

### Added

- **Tiles from the catalog.** Every `ui` surface of the catalog is a tile on
  the overview, an add-on's included; only Mein Bereich and the manager are
  left out. Stopped modules show the kit state `stopped` (#75).
- **Guidance.** Every main page opens with the kit's lead and a short
  explanation with a link to the words on the help page; the welcome adds
  steps for connections, data and access; a connection without access offers
  a prepared request to the contact point, an unreachable one "try again
  later" (#84).
- **Operations in "Aktivität".** The person's own operations from
  `GET /v1/me/operations` of papaia-audit join the module entries, titled
  from the catalog, without double entries (papaia-kit#103). The latest 100
  are read; a note says so when the period holds older ones.
- **Tasks of add-ons in "Meine Aufgaben".** The tasks of every installed
  add-on that serves the task routes are collected next to those of Flow,
  Data and Studio (Fidonis/papaia-kit#109). An item shows the name of its
  source as the catalog gives it, the same as the line for a source that does
  not answer, and links into the add-on's surface. The area needs a confirmed
  pairing with the audience of such an add-on.
- **`ME_COOKIE_DOMAIN`.** The platform domain the frame cookies `pk_ui` and
  `pk_sidebar` are set for (a lower-case host name such as
  `papaia.example.org`); empty, they stay cookies of the area's own host. A
  domain that does not cover the host of `ME_PUBLIC_URL` stops the start,
  because a browser would drop both cookies (#82).

### Changed

- **Kit 0.4.0.** The area binds papaia-kit 0.4.0 in place of 0.3.1 (wheel and
  npm package under `vendor/papaia-kit/0.4.0/`, digests in `kit.lock`). The
  frame takes the look of the manager: the brand names the product ("papAIa
  Me") where the installation keeps the platform's name and links to the
  start page of the area, every navigation row has a symbol, and the sidebar
  ends with the releases of the platform and of the area. `pk_sidebar` is set
  with the kit's own function for `ME_COOKIE_DOMAIN`. Running text takes the
  full width of the page. The check of the person's own operations is the
  kit's (`validate_person_page`) instead of a copy here. The kit marks the
  release as visual: papaia-manager, papaia-work and the area move to it
  together.
- **My connections as a list.** "Meine Anbindungen" shows one list row per
  connection (name and kind, state as word and symbol, "Was darf ich hier?",
  the one next step) in place of one card each (#88).
- **"Meine Daten" as tables.** One table per module over the full width
  (Datenart, Anzahl, Wozu); retention and deletion route are one line below
  the table when they are the same for every category, else columns; the
  module's own page does the same, correction included, and both say
  "Aufbewahrung". A module declaring `erasure: none` throughout keeps
  business records the person edits in the module itself: no request for
  correction or deletion, its request routes answer "not found", its table
  shows kind, count and purpose with no line below, and the card links "In
  <Modul> öffnen" when the catalog names the module's surface (in a new tab
  when the surface opens in one). The lead of "Meine Daten" and the welcome
  step promise neither correction nor deletion. On "Meine Daten" each module
  that answers is closed at first; its name opens it and shows its table and
  action (#89).
- **Navigation.** The area's own pages and the help page come first, then
  the settings for every module, then one group per module (#83).
- **Wording.** Plural forms for counts; plain German with one word list
  ("gerade nicht erreichbar", "Ansprechstelle") (#83, #84).

### Fixed

- **Fixed shadow packages in the image.** The image takes login and passwd
  1:4.13.1+dfsg1-0+deb12u1 (CVE-2026-150246, HIGH) in its package upgrade
  step; the pinned base still ships 1:4.13+dfsg1-1+deb12u2.
- **Two builds of one commit give the same image again.** Since 0.2.1 the
  package upgrade step left `/var/log/alternatives.log` with the time of the
  build in it.
- **Tasks of modules a person does not see.** "Meine Aufgaben" asks only the
  sources whose module the person's roles show, so no line says that Flow or
  the CRM is not reachable to someone without a role there. Under the
  security profile `kritis` a task source without https is not called.
- **Design gate.** It knows the kit's check `appearance-label` and no longer
  `measure`, which the kit dropped; a test compares the list with the kit's
  (#80).
- **Roles of the access token.** The module switcher and the tiles read the
  person's roles from the access token as well, because Keycloak writes
  `realm_access` there alone; a role given or taken shows from the next
  token refresh on (#81).
- **Language and appearance from another module.** Before every page the
  area compares the etag in `pk_ui` with its session and reads `prefs` again
  when they differ; a `pk_ui` older than the record is renewed with the page
  (#82).
- **Missing pairing to the settings service.** While the provider refuses
  the exchange for `papaia-prefs`, pages and saves say that Mein Bereich has
  no access yet and name the contact point (403) instead of "try again
  later"; the attempt is audited as `denied` with `exchange_refused`.
- **Refused exchange on "Meine Anbindungen".** A token exchange the provider
  refuses (`forbidden_or_not_found`, no pairing `papaia-me -> <audience>`
  yet) reads "Noch nicht freigegeben" with the contact point as next step,
  not "gerade nicht erreichbar"; a connection that does not answer keeps
  "nicht erreichbar" (#88).
- **Linked accounts before their approval.** While the provider refuses the
  exchange for `papaia-connect` (no pairing `papaia-me -> papaia-connect`
  yet), "Zugangskonten" and its section on "In meinem Namen" say that linked
  accounts are not approved yet and that the administration approves them,
  without an error box or reference; "In meinem Namen" then leaves out the
  link to the page. Without accounts the page says how one is created.
- **Plain words in "Aktivität".** Operations of Mein Bereich and of the
  settings store read "Mein Bereich" and name the change ("Erscheinungsbild
  geändert", "Abgemeldet"); the workplace's connection approvals read
  "Anbindung freigeschaltet"; the catalog's titles still come first, ids
  last. The store's row of a change Mein Bereich names itself is no longer
  shown twice. A result other than done reads "nicht gespeichert (keine
  Berechtigung)" or "fehlgeschlagen"; the reference is set smaller. The filter
  offers "Mein Bereich" and each catalog entry the operations come from, and
  modules without activity read "CRM und Dokumente melden keine
  Aktivitäten."
- **Welcome without a contact point.** When the catalog names no contact
  point, the steps on tiles and on missing access say "Fragen Sie Ihre IT
  nach Zugang." instead of promising that a tile names it; the settings step
  names both "Ansehen" and "Ändern".
- **Export wording.** "Meine Daten" and the export page both say "Sie
  erhalten ein ZIP-Archiv mit einer Datei je Modul."; the export page is
  headed like its button, "Alle Daten exportieren", and its breadcrumb leads
  back to "Meine Daten".
- **No delete button for nothing.** A category the person deletes herself
  shows the red "Löschen" only while it holds something; at count 0 the
  way of deletion is still named.
- **Wording.** A connection is named in quotes ("keinen Zugang zu
  „Dokumentenarchiv“"); "Meine Daten" points to further services "weiter
  unten" only when their list is there; a module's settings row named like a
  row above it carries the module's name ("Flow-Benachrichtigungen").
- **Cards without values.** A settings card on the overview says
  "nur angezeigt" only when its values are there but cannot be changed here;
  a group the module sent no values for, or a module that does not answer,
  says that, as the group's page does.

## [0.2.1] - 2026-12-12

A maintenance release for suite 1.12.0: the area binds kit 0.3.1 like
papaia-manager 1.10.0 and papaia-work 0.2.0, because the modules of a suite
that render kit UI move to 0.3.1 together, and the image takes the fixed
glibc and util-linux packages. Functions and interfaces are unchanged; the
core profile `me` pins `ghcr.io/fidonis/papaia-me:0.2.1` in place of 0.2.0.

### Changed

- **Kit 0.3.1.** The area binds papaia-kit 0.3.1 in place of 0.2.0 (wheel and
  npm package under `vendor/papaia-kit/0.3.1/`, digests in `kit.lock`); every
  page carries the stamp 0.3.1 and the image the label `platform-kit` 0.3.1.
  Above the kit's width cap the page column is centred; the area uses no side
  panel, so nothing else moves. The kit marks 0.3.0 and 0.3.1 as visual: the
  modules of a suite that render kit UI move to 0.3.1 together.

### Security

- **Fixed glibc and util-linux in the image.** The image takes libc6 and
  libc-bin 2.36-9+deb12u15 (CVE-2026-136270, HIGH) and the util-linux
  packages 2.38.1-5+deb12u4 (CVE-2026-53613, HIGH) in its package upgrade
  step; the pinned base still ships 2.36-9+deb12u14 and 2.38.1-5+deb12u3.

## [0.2.0] - 2026-12-05

The personal area for the workplace: it shows and changes the settings the
workplace declares, has the page "Konto" with the profile of the sign-in
service, keeps the mail channel off instead of refusing to start while the
area has no https address, and binds kit 0.2.0. The core profile `me` pins
`ghcr.io/fidonis/papaia-me:0.2.0` in place of 0.1.1.

### Added

- **Page "Konto".** `/account` shows the profile as the sign-in service names
  it (name, first and last name, user name and email address of the ID token)
  and links the account console of the sign-in service, where these details
  change; papaia-work sends its own profile page here. The navigation leads to
  this page instead of linking the console directly. The console address is
  `ME_ACCOUNT_URL` or, while it is empty, `<issuer>/account` as before.
- **Multiline text.** A setting of type `multiline_text` (personal-area
  contract version 2) is a text area with its length limit; line breaks reach
  the module as LF. A value that is content of the person (`content: true`)
  stays out of the summary on the overview. This lets the area show and change
  the notes for the model that the workplace declares.

### Changed

- **Kit 0.2.0.** The area binds papaia-kit 0.2.0 in place of 0.1.0 (wheel and
  npm package under `vendor/papaia-kit/0.2.0/`, digests in `kit.lock`); every
  page carries the stamp 0.2.0 and the image the label `platform-kit` 0.2.0.
  The area uses neither the module panel nor module assets of the shell, so
  its pages render as before.
- **Mail without the link of Mein Bereich.** With the mail relay set up but no
  https address of Mein Bereich (`PREFS_NOTIFICATIONS_URL` empty), `prefs`
  starts and the mail channel is off with the reason `no_address`, instead of
  refusing to start; the page "Benachrichtigungen" shows it greyed out. The
  personal area can thus run in an installation whose address is not https.

## [0.1.1] - 2026-12-01

A security release of the image. The area and its interfaces are unchanged;
the core profile `me` pins `ghcr.io/fidonis/papaia-me:0.1.1` in place of
0.1.0.

### Security

- **Fixed zlib in the image.** The image takes zlib1g 1:1.2.13.dfsg-1+deb12u1
  from bookworm-security in its package upgrade step (CVE-2026-85091, HIGH);
  the pinned base still ships 1:1.2.13.dfsg-1.

## [0.1.0] - 2026-11-29

The first release of papaia Me, the personal area of the Fidonis AI Plattform.
It runs as the core profile `me` from the image
`ghcr.io/fidonis/papaia-me:0.1.0` (`linux/amd64`, `linux/arm64`); the core
README describes how to enable it. There is no earlier release and no upgrade
path from one.

### Added

- **Personal area `me-web`.** A person signs in once and sees, in one place,
  the settings each connected module keeps about them. The area keeps none of
  them: it reads each module's declaration (personal-area contract versions 1
  and 2, modules of version 2 from the platform catalog), renders a form from
  it and talks to the module with a token valid for that module only. A new
  module appears without a restart; a declaration that does not match the
  catalog does not appear.
- **Overview, search and help.** One tile per module the person may open,
  modules she may not open greyed with the installation's contact, "Meine
  Aufgaben" with the open tasks of every module, three welcome steps, a search
  over the titles and hints of every group, and a help page with the area's
  terms.
- **Settings pages.** Every group of a module as a form of the platform kit
  with labels, hints and field errors; saving sends the version shown
  (`If-Match`) and an `Idempotency-Key`; a change made elsewhere in between,
  an expired undo and a refusal of the module are explained with what to do
  next. "Rückgängig" for 15 seconds after a reversible change, a confirmation
  page before ending or deleting an entry, and a receipt with its id
  afterwards.
- **Notifications, language, appearance and time zone.** The page
  "Benachrichtigungen" sets preferred and fallback channel, the waiting time
  of the fallback and quiet hours; language, appearance and time zone are set
  on the platform group and in the account menu. All of them are stored in
  `prefs` and followed by every module.
- **Memory and reminders of the assistant.** "Gedächtnis" lists, corrects and
  deletes the entries the assistant keeps about the person, or the whole
  memory after a fresh sign-in. "Erinnerungen" shows planned, waiting and
  closed reminders with their weekday in the reminder's time zone, and
  changes, calls off, snoozes, restores and creates them without any language
  model.
- **"In meinem Namen".** The delegations other modules hold for the person,
  one row per purpose with grant, last use and end, revocable at the holder;
  the services that act without a person are named as information.
- **"Meine Anbindungen".** One card per connection of the catalog with its
  state and the person's rights there, as a summary without names.
- **"Zugangskonten".** With the connection registry installed and paired, the
  person sees her linked accounts there, per account the modules that may use
  it with grant, last use and end, and the last uses. "Erlaubnis beenden" ends
  one module's permission after a confirmation, without a fresh sign-in; the
  other modules keep theirs. "In meinem Namen" lists these modules too.
- **"Meine Daten".** Per module and data category: count, purpose, retention
  and how to delete. A module that does not answer is named, and services
  without an overview are listed with the data protection contact. The export
  `papaia-meine-daten-<date>.zip` holds one file per module, an index and a
  readme in German and English. A category is deleted in the module after a
  fresh sign-in and a confirmation, or a deletion or correction is requested
  with a prepared text for the data protection contact.
- **Activity.** The person's own changes in every module and every read of
  the audit log about her (time, role, period; never the reader's name).
- **Preference store `prefs`.** Notification channels, waiting time of the
  fallback, quiet hours, time zone, language, appearance and the welcome hint
  per surface, read and written by the person only through
  `/api/v1/preferences/me`. The notify service accounts read a fixed subset
  of a person's preferences through `/api/v1/preferences/{sub}`. The operator
  can switch channels off for the installation (`PREFS_DISABLED_CHANNELS`);
  `GET /api/v1/channels` reports their state, and the page greys them out.
  "Testnachricht senden" on the page "Benachrichtigungen" sends a test
  message per available channel: `prefs` mails the verified address of the
  person's token through the platform's mail relay
  (`POST /api/v1/channels/mail/test`, `PREFS_SMTP_HOST` and related settings),
  the assistant posts into the chat; at most 3 per person and channel in 10
  minutes, kept in `prefs-db`.
  `prefs` creates and upgrades the schema of `prefs-db` with numbered
  migrations at start; a failing step changes nothing, a database of a newer
  release is refused.
- **Accessibility.** Every page works without script, at 320 px width and at
  200 % zoom; focus moves to messages, errors are alerts, required fields are
  marked, and the area's own pages follow the kit's design checks in both
  themes.
- **Operation.** Backup declaration `docker/me/backup.yaml` (nothing of
  `me-web`, a logical dump of `prefs-db`), the operations guides for
  installation, upgrade and backup and for the separation of persons, the
  documents for the works council and the data protection officer, the
  traceability table of the MUSS criteria with the passing runs of the
  release candidate (checked by `make check-traceability`), and the list of
  every variable the image reads (`src/app/env-contract.json`).
- **Checks against a running stack.** A conformance program for the API of a
  connected module (`make conformance`) and an acceptance suite that drives
  the area in a stack (`make acceptance`).
- **Release.** The workflow publishes only for tags `vX.Y.Z`: it checks the
  tag, builds and scans the image, pushes both architectures with an SBOM,
  compares the pushed digest with the registry, signs it by digest and
  verifies the signature. `scripts/verify_signature.py` checks a downloaded
  signature without cosign, and `make release-dry-run` runs the same steps on
  a test tag against a local registry. `.github/branch-rules.yml` holds the
  rules of `main` and the release branches: merged only through a pull request
  or the merge queue, squashed, with every CI job green.
- The platform kit 0.1.0 is vendored with its digests in `kit.lock`: the
  files of the kit release v0.1.0 (commit `b0d9d81`). Its shell indents
  quotes, names the light/dark switch by the appearance it turns on
  ("Dunkler Modus"/"Heller Modus", also when the system setting is followed)
  and labels the mobile menu button "Menü"/"Menu" with its symbol.
- Community files: code owners, issue forms, pull request template,
  dependabot, release-drafter and the milestone workflows that label issues
  on merge into `releases/x.y.z` and close them when the release is
  published. The contribution guide names the commit rules.
- The image carries the own license and the third-party list, with the kit's
  fonts and symbols and their licenses, under `/usr/share/licenses/papaia-me/`.
- A nightly dependency scan of the default branch (`dependency-scan.yml`,
  the pinned osv-scanner of the CI); a new finding fails the run.

### Changed

- **Connection registry `papaia-connect`.** The area finds the registry by
  the catalog entry `connect` with the audience `papaia-connect` (scope
  `aud-papaia-connect`), the names of the module in the naming register of
  papaia-kit 0.1.0. The core profile `connect` mounts the client certificate
  as `ME_CONNECT_CA_FILE`, `ME_CONNECT_CERT_FILE` and `ME_CONNECT_KEY_FILE`
  (before `ME_CONNECTIONS_*`).
- **Address of the area.** `docker/me/compose.yaml` no longer defaults
  `ME_PUBLIC_URL` to `http://localhost:8130`: empty, the address is the
  catalog entry `me`. Only the development overlay
  `docker/me/compose.direct-port.yaml` sets the loopback address.

### Security

- Sign-in with the authorisation code flow and PKCE; a server-side session in
  a cookie signed with `ME_SESSION_SECRET`; token exchange with exactly one
  audience per module and a check of every issued token; back-channel
  sign-out ends every session of the person.
- A fresh sign-in of at most 300 seconds is required for the full export, a
  new memory export, deleting the whole memory and deleting a data category.
- A session another identity took over is refused; sign-out and a new
  sign-in clear the browser's data of the area; every page carries security
  headers and `Cache-Control: no-store`; writing requests from another origin
  are refused.
- Every write, deletion, request, sign-out and refusal is written as one
  `papaia.audit/1` row with the correlation id the module received, never
  with values or tokens.
- A declaration that claims another add-on's catalog entry is refused; the
  area never writes to a module under another declaration's title.
- Base images, the copies of other modules' recorded answers and every CI
  action are pinned by digest. CI scans the full history for secrets, the
  lock file for known vulnerabilities and the built image for fixable HIGH
  and CRITICAL findings, and checks the sign-off of every commit.
- Image scan: the scanner writes its complete report and the gate decides. A
  CRITICAL or HIGH finding with a fix fails the scan; one without a fix passes
  and is listed in `no-fix.txt` and the step summary. CI and the release keep
  the report and `no-fix.txt` as the artifact `image-scan-report` for 90 days;
  the list is reviewed monthly (docs/release.md, "Image scan"). A scan
  exception only takes the digest-scoped form for a third-party image of at
  most 14 days with the security officer's countersignature; the own image is
  never excepted. `make scan-gate-selftest` checks the gate on seeded reports
  on every pull request.
- The image upgrades `libpam-modules`, `libpam-modules-bin`, `libpam-runtime`
  and `libpam0g` from 1.5.2-6+deb12u2 to 1.5.2-6+deb12u3 (CVE-2025-6020,
  HIGH) and `libzstd1` from 1.5.4+dfsg2-5 to 1.5.4+dfsg2-5+deb12u1
  (CVE-2026-124851, HIGH) on `linux/amd64` and `linux/arm64`: no digest of the
  base `python:3.12.16-slim-bookworm` carries the fixes yet, and the step goes
  away with the next base re-pin. The scan gate and the exception file are
  unchanged.
- Tests only: the checks for "no token in a URL, a page or a log" parse the
  URL and look for token parameters (by name, even when empty), JWTs (a JSON
  header with `alg` in the first of three or five base64url segments) and
  every token the stand-in provider issued, instead of searching for the
  substring `eyJ`, which random `state`, `nonce` and PKCE values hold by
  chance. No product code changed.
- Audit delivery: Me is one audit source (`papaia-me`) with one outbox, the
  kit outbox in `prefs-db`, so papaia-audit sees one gapless numbering.
  `prefs` writes its rows as `papaia-me/prefs` (the token audience stays
  `papaia-prefs`); papaia-audit refuses a writer outside the source of the
  client certificate, and the former writer `papaia-prefs` left the rows in
  the outbox. Schema migration 2 rewrites the writer of rows still queued
  (the outbox body is the kit's plain JSON without hash or signature; the
  chain is built by papaia-audit at ingest). `me-web` keeps no volume and
  wrote its rows to the container log only; it now hands the rows of each
  request to `prefs` (`POST /internal/v1/audit/rows`) before the answer
  leaves, signed with the key of the `papaia-me` source certificate in
  `ME_AUDIT_CLIENT_DIR`. `prefs` checks the signature with the same
  certificate, accepts only the writer `papaia-me/me-web`, refuses stale
  hand-overs and recognises a repeated one by its id (schema migration 3).
  The hand-over is tried up to three times within the request; if `prefs`
  does not take the rows, the request answers 503 and the log names reason
  and correlation ids. The log line stays, without `source_seq`. `ME_AUDIT_URL`
  requires `ME_AUDIT_CLIENT_DIR`; without the folder rows go to the log only
  and the start logs one warning. `GET /readyz` of `prefs` reports the outbox
  depth and the age of its oldest row.
- Tests only: the checks that an audit row, a response or a log holds no
  stored value (PLT-84-A1 and the other "no value in rows, logs and
  responses" checks) compare field by field with `tests/value_checks.py`
  instead of searching the serialized text, where a row's own timestamp held
  `20:00` at 20:00 UTC by chance (run 45659994380). A value counts as a whole
  word, a JSON-quoted string or a dict key; a guarded date also counts inside
  a timestamp and a guarded instant in every spelling of the same instant;
  timestamp fields must be strict timestamps. The prefs tests run on a frozen clock (`ME_TEST_FROZEN_TIME`
  sets its instant) and write sentinel values. No product code changed.
- Reproducible image: two cold builds of one commit give the same index
  digest, so the pinned digest can be rebuilt from the tagged commit. `pip`
  writes no byte code; `python -m compileall --invalidation-mode
  unchecked-hash` writes it with a source hash instead of the install time.
  The Dockerfile declares `ARG SOURCE_DATE_EPOCH` before its first `RUN`
  (`useradd` uses the commit time, `--no-log-init`); `make image` and the
  release pass the commit time, and the release exports with
  `rewrite-timestamp=true`. `make check-reproducible` guards these points,
  `make image-check` checks the byte code and the start of both services in
  the built image, `make image-repro` builds twice and compares the digests
  (docs/release.md, "Reproducible build").

### Deferred

Deferred until Studio and Data are released: papaia Studio and papaia Data
appear after this release, so the part of the following acceptance criteria
that needs one of them is proven in the joint test with both modules when
they are released; until then the area
shows them like any other connected module. The references are explained in
[docs/requirement-ids.md](docs/requirement-ids.md); `docs/traceability.md`
marks the same rows.

- ME-01-A1: the overview shows a tile for the real Studio and Data.
- ME-01-A3: the search finds a group of the real Studio by its title.
- ME-02-A1: a value saved in the area is read back in every real module,
  including Studio and Data.
- ME-19-A2: the conformance program passes against Studio and Data.
- ME-20-A1: the settings of Studio and Data in the area match their own
  settings pages.
- ME-20-A2: an app in Studio and a saved analysis in Data appear in the
  area.
- ME-25-A2: `addon install` of Studio checks its declaration.
- ME-28-A1: the user menu of Studio and Data leads to the area.
- ME-30-A5: the same person is recognised in all modules, Studio and Data
  included.
