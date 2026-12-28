# Installation, Upgrade und Sicherung (Betrieb)

Diese Seite richtet sich an den Betrieb. Sie beschreibt, was Mein Bereich (`me-web`) und
der Einstellungsdienst `prefs` bei Installation, Upgrade, Sicherung und Wiederherstellung
tun und was dabei für die Personen gilt. Die Schritte selbst führt der Installer des Kerns
aus (Profil `me`); dessen öffentliche Anleitung beschreibt Aktivieren, Adresse und
Deaktivieren:
[Mein Bereich (`me`) in der Anleitung des Kerns](https://github.com/Fidonis/papaia/blob/main/README.md#mein-bereich-me).

papaia Me 0.1.0 ist das erste Release. Ein Upgrade von einem früheren Release gibt es
deshalb nicht; die Abschnitte zum Upgrade gelten für spätere Releases.

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf Anforderungen der Suite; was sie
bedeuten, steht unter [Requirement references](requirement-ids.md).

## Was wo liegt

| Dienst | Zustand | Gesichert |
|---|---|---|
| `me-web` | **keiner.** Sitzungen, getauschte Tokens und vorige Werte für „Rückgängig“ liegen nur im Arbeitsspeicher; Dateisystem schreibgeschützt, kein Volume, `/tmp` im Arbeitsspeicher | nichts |
| gerenderte Registry | `$PAPAIA_CONFIG_DIR/personal-settings/registry.yaml`, lesend eingebunden | mit dem Konfigurationsordner; nach der Wiederherstellung neu gerendert aus den aktiven Modulen |
| `prefs` | keiner im Container; alles in `prefs-db` | – |
| `prefs-db` | Einstellungen je Person, Warteschlange der Audit-Zeilen, Schemastand `prefs_schema` | logischer Abzug (`pg_dump --format=custom`) und Volume `prefs-db` |

Die Erklärung dazu steht in `docker/me/backup.yaml`; `make check-backup` (Teil von
`make lint`) prüft sie gegen `docker/me/compose.yaml`.

## Betrieb mit genau einer Instanz

Mein Bereich wird mit **genau einer Instanz** von `me-web` betrieben. Die Sitzungen liegen
im Arbeitsspeicher dieser einen Instanz; eine zweite Instanz kennt sie nicht, und eine
Person würde zwischen den Instanzen abgemeldet. Auch `prefs` läuft mit einer Instanz und
einem Worker, weil die Audit-Zeilen über genau eine Zustellschleife je Quelle gehen.

**Sitzungen überstehen keinen Neustart.** Nach jedem Neustart von `me-web` (auch nach einem
Upgrade oder einer Wiederherstellung) sind alle Personen abgemeldet und melden sich neu an.
Einstellungen gehen dabei nicht verloren: Sie liegen in den Modulen und in `prefs-db`.
Was in einem offenen Formular stand, ist nach dem Neustart nicht mehr vorgehalten; Mein
Bereich zeigt das Formular nach der Anmeldung leer.

## Installation

- `prefs` legt sein Schema beim ersten Start selbst an. Erst danach nimmt der Dienst
  Anfragen an; schlägt das fehl, startet er nicht und schreibt eine Zeile ohne Werte ins
  Protokoll.
- Nach der Installation zeigt die Übersicht alle aktiven Module, sobald deren Erklärung in
  der gerenderten Registry steht.
- **Benachrichtigungskanäle abschalten.** Gibt es keinen Mail-Ausgang oder keinen Assistant,
  schaltet die Verwaltung den Kanal für die ganze Installation ab:
  `PREFS_DISABLED_CHANNELS=mail` (bzw. `chat_window`, beide durch Komma getrennt). Ein
  unbekannter oder doppelter Name verhindert den Start von `prefs`. Wirksam wird die
  Einstellung nach einem Neustart von `prefs`. Danach ist der Kanal auf der Seite
  „Benachrichtigungen“ ausgegraut („Von der Verwaltung abgeschaltet.“) und nicht mehr
  wählbar. Hatte eine Person ihn gewählt, bleibt ihre Wahl gespeichert. Die Seite zeigt ihr
  dann einen Hinweis und nennt den Kanal, über den Nachrichten jetzt kommen. Personen
  können die Einstellung nicht ändern.
- **Testnachricht per Mail.** Die Schaltfläche „Testnachricht über E-Mail senden“ auf der
  Seite „Benachrichtigungen“ braucht den Mail-Ausgang der Plattform: `PREFS_SMTP_HOST`
  (Dienstname des Relais im Stack-Netz) und `PREFS_SMTP_PORT` (Vorgabe 587, einfaches
  SMTP ohne Anmeldung). Mit Host sind auch nötig: `PREFS_MAIL_FROM` (Absenderadresse der
  Absenderdomäne des Relais), `PREFS_INSTALLATION_NAME` (Name der Installation, höchstens
  60 Zeichen) und `PREFS_NOTIFICATIONS_URL` (https-Verweis auf die Seite
  „Benachrichtigungen“). Fehlt eine dieser Angaben oder ist sie ungültig, startet `prefs`
  nicht und nennt die Variable. Ausnahme: Ist `PREFS_NOTIFICATIONS_URL` leer, weil Mein
  Bereich keine https-Adresse hat, startet `prefs`, und der Kanal „E-Mail“ ist aus
  (`GET /api/v1/channels`: `disabled` mit dem Grund `no_address`): Niemand kann ihn
  wählen, die Testnachricht per Mail sendet nichts, und die Seite „Benachrichtigungen“
  zeigt ihn ausgegraut. Ohne `PREFS_SMTP_HOST` antwortet die Testnachricht mit
  „nicht verfügbar“, sonst läuft `prefs` normal. `prefs` muss das Relais im Netz erreichen;
  es hält keine Zugangsdaten eines Mailservers. Je Person und Kanal gehen höchstens 3
  Testnachrichten in 10 Minuten hinaus; die Zählung liegt in `prefs-db` (Tabelle
  `channel_tests`, Einträge älter als 10 Minuten werden beim nächsten Aufruf gelöscht).

## Upgrade

- **Schema von `prefs-db`.** `prefs` bringt die Datenbank beim Start auf den Stand seiner
  Version: nummerierte Schritte, jeder genau einmal, alle in einem Vorgang; jeder Schritt
  wird in `prefs_schema` vermerkt. Schlägt ein Schritt fehl, bleibt die Datenbank, wie sie
  war, und `prefs` startet nicht. Eine Datenbank, die vor der Schemaversionierung angelegt
  wurde (von Entwicklungsständen vor dem ersten Release, ohne `prefs_schema`), wird mit
  ihren Einträgen übernommen.
- **Zweites Upgrade auf dieselbe Version** ändert nichts.
- **Datenbank einer neueren Version** (zum Beispiel nach dem Zurückgehen auf ein älteres
  Image ohne Wiederherstellung) wird nicht verwendet: `prefs` startet nicht und nennt
  den Schemastand. Abhilfe: das Image der Version starten, die die Datenbank geschrieben
  hat, oder den Wiederherstellungspunkt vor dem Upgrade einspielen.
- **Upgrade von Mein Bereich allein** (auch auf eine Fehlerbehebungsversion) startet
  `me-web` neu. Folge: Alle Personen sind abgemeldet. Keine Einstellung geht verloren.
- **Upgrade auf 0.3.0.** Neu ist `ME_COOKIE_DOMAIN`: die Domain, für die Mein Bereich
  Sprache, Erscheinungsbild und den Zustand der Seitenleiste mit den anderen Modulen
  teilt. Der Kern setzt den Wert ab Version 1.14.0 selbst. Passt er nicht zur Adresse von
  Mein Bereich (`ME_PUBLIC_URL`), startet `me-web` nicht und nennt die Variable; leer
  gilt die Einstellung nur für die eigene Adresse. Aufgaben eines Add-ons erscheinen,
  sobald die Kopplung `papaia-me -> <Audience des Add-ons>` mit der Wirkung `r`
  bestätigt ist.
- **Upgrade auf 0.4.0.** Neu ist die Seite „Meine Dokumente“. Sie erscheint, sobald der
  Katalog beim Suchserver (Kernprofil `rag`, Eintrag `qdrant.collections`) die Vorgänge
  `add_personal_document`, `list_personal_documents`, `export_personal_documents` und
  `delete_personal_document` ausweist und die Kopplung `papaia-me -> mcp-qdrant` mit den
  Wirkungen `r`, `w` und `d` bestätigt ist. Ohne die Kopplung zeigt die Seite „noch nicht
  freigegeben“; ohne den Katalogeintrag gibt es sie nicht. PDF-, DOCX- und ODT-Dateien nimmt
  die Seite an, sobald die Deklaration von `add_personal_document` im Katalog die Eigenschaft
  `file` trägt (Suchserver ab 0.7.0 mit `RBAC_EXTRACT_URL` auf den Textauslesedienst des
  Profils `rag`); sonst nur TXT und Markdown. Mein Bereich braucht dafür keine Einstellung.
- **Upgrade auf 0.5.0.** Neu sind die Seiten für das Gedächtnis der Plattform. Es gibt sie,
  solange der Kern (ab Version 1.16.0) sein Profil `memory` betreibt; den Zugang von Mein
  Bereich zu `papaia-memory` richtet der Kern selbst ein, eine Kopplung ist dafür nicht zu
  bestätigen. Ohne das Profil bleibt „Gedächtnis“ die Seite von Assistant. Die Suche in „Meine
  Dokumente“ erscheint, sobald der Katalog beim Suchserver auch `search_personal_documents`
  ausweist; die bestätigte Kopplung `papaia-me -> mcp-qdrant` genügt dafür. Mein Bereich
  braucht für beides keine Einstellung.

## Sicherung

- `me-web` hat nichts zu sichern.
- `prefs-db` wird logisch gesichert: Im Container `prefs-db` läuft
  `pg_dump --format=custom` über den lokalen Socket, ohne Kennwort auf der Befehlszeile;
  der Abzug geht über die Standardausgabe ins Archiv. Daneben sichert der Kern das Volume
  `prefs-db` wie jedes Kern-Volume.
- Die Registry wird mit dem Konfigurationsordner gesichert.

## Wiederherstellung

1. Der Abzug wird im Container `prefs-db` mit `pg_restore --clean --if-exists
   --single-transaction --exit-on-error` eingespielt (von der Standardeingabe). Ein Fehler
   bricht das Einspielen ganz ab; die Datenbank bleibt dann, wie sie vorher war.
2. `prefs` wird neu gestartet und bringt das Schema des eingespielten Standes auf seine
   Version (siehe Upgrade).
3. Der Kern rendert die Registry neu; sie entspricht danach den aktiven Modulen.
4. Die Personen melden sich neu an. Mein Bereich zeigt dieselben Module und Werte wie zum
   Zeitpunkt der Sicherung.

**Wichtig:** Eine Wiederherstellung von `prefs-db` auf einen älteren Stand setzt die
Einstellungen **aller** Personen auf diesen Stand zurück. Änderungen nach der Sicherung
sind dann weg; die Personen sollten darüber informiert werden.

## Zugriffsprotokoll (Audit-Log von `me-web`)

**Zweck.** Mein Bereich schreibt eine Zeile je Vorgang, der etwas ändert, sendet, löscht
oder abgelehnt wird: Abmeldung, Export, jeder Schreibvorgang in einem Modul oder in `prefs`,
jede Ablehnung (fremde Seite, abgelehnter Token-Tausch, übernommene Sitzung). Die Zeilen
belegen, wer wann was in Mein Bereich ausgelöst hat, und tragen dieselbe Vorgangskennung,
die die Person in der Quittung sieht und die das Modul erhält (ME-35-A2). Lesen ohne
Ablehnung erzeugt keine Zeile. Welche Vorgänge es gibt, listet die
[Unterlage für Betriebsrat und Datenschutz](privacy/mein-bereich.md#3-was-protokolliert-wird).

**Weg.** `me-web` prüft jede Zeile gegen das Schema des Kits und schreibt sie als eine
JSON-Zeile im Format `papaia.audit/1` in sein Container-Log (Logger `papaia.audit`). Zugestellt
wird sie über `prefs`: Mein Bereich ist **eine** Quelle des zentralen Audits (`papaia-me`), und
`papaia-audit` nummeriert je Quelle lückenlos. Darum hat die Quelle genau eine
Warteschlange, die Tabelle `audit_outbox` in `prefs-db`. `me-web` hat keine Datenbank und
kein Volume (ME-36-A1); es übergibt die Zeilen einer Anfrage an `prefs`
(`POST /internal/v1/audit/rows` unter `ME_PREFS_URL`), bevor die Antwort die Person
erreicht. Die Übergabe ist mit dem Schlüssel des Quellzertifikats `papaia-me`
(`ME_AUDIT_CLIENT_DIR`) signiert; `prefs` prüft die Signatur mit demselben Zertifikat
(`PREFS_AUDIT_CERT_FILE`) und nimmt nur Zeilen des Schreibers `papaia-me/me-web` an. `prefs`
reiht sie in dieselbe Folge wie seine eigenen Zeilen (Schreiber `papaia-me/prefs`) und stellt
alle über mTLS an `papaia-audit` zu. Ohne `ME_AUDIT_CLIENT_DIR` (Entwicklung) gehen die
Zeilen nur ins Container-Log; der Start meldet das einmal als Warnung.

**Wenn `prefs` nicht erreichbar ist.** `me-web` versucht die Übergabe innerhalb der Anfrage
bis zu dreimal (Wartezeit 0,2 s und 0,5 s; dieselbe Übergabe-Kennung, `prefs` legt eine
wiederholte Übergabe nicht doppelt ab). Nimmt `prefs` die Zeilen nicht an, antwortet
`me-web` mit einem Fehler (503) statt mit dem Ergebnis, und das Fehlerprotokoll von
`me-web` nennt Grund, Zahl der Zeilen und ihre Vorgangskennungen (`audit rows not handed to
prefs`). Die Zeile selbst steht im Container-Log. Die Wirkung kann schon eingetreten sein
(eine Abmeldung, ein Schreibvorgang im Modul); das Modul protokolliert sie selbst mit
derselben Vorgangskennung. Eine Ablehnung durch `prefs` (4xx, zum Beispiel ein falsches
Zertifikat) wird nicht wiederholt; Grund und Code stehen im Log beider Dienste, nie der
Inhalt der Zeile. Die Tiefe der Warteschlange und das Alter der ältesten Zeile meldet
`prefs` unter `GET /readyz` (`audit_outbox`).

**Felder** einer Zeile von `me-web`:

<!-- abgleich: zugriffsprotokoll -->
| Feld | Inhalt |
|---|---|
| `format` | immer `papaia.audit/1` |
| `time` | Zeitpunkt in UTC, auf Millisekunden |
| `correlation_id` | Vorgangskennung, dieselbe wie in der Quittung und beim Modul |
| `writer` | immer `papaia-me/me-web` |
| `event` | `operation`, `login_failed` oder `exchange_rejected` |
| `result` | `allowed`, `denied` oder `error` |
| `role` | wer den Vorgang auslöste: `caller` (die Person) oder `server` (Mein Bereich) |
| `sub` | Kennung der Person beim Anmeldedienst, nie ihr Name |
| `identity_kind` | immer `person`; Mein Bereich hat kein Dienstkonto |
| `service_account` | immer leer |
| `azp` | der Client von Mein Bereich (`papaia-me`) |
| `catalog_id` | Katalogeintrag des Ziels: `me.session` oder das Modul, in das geschrieben wurde |
| `operation` | Name des Vorgangs, z. B. `logout`, `data_export`, `me.write` |
| `effect` | `read`, `write`, `send`, `delete` oder `check` |
| `error_code` | Grund einer Ablehnung, z. B. `foreign_origin`, `step_up_required` |
| `detail` | nur `count`: Anzahl gelöschter Einträge |
| `object_ref` | nur bei übernommener Sitzung: die Person, deren Sitzung es war |
| `aud` | nur bei abgelehntem Token-Tausch: das Modul, für das getauscht werden sollte |
<!-- ende abgleich -->

Eine Zeile enthält **nie** Werte, Texte, Suchbegriffe, Feldinhalte, Tokens oder Adressen mit
Abfrageteil (ME-35-A1). Das Schema des Kits hat dafür keinen Platz.

**Empfohlene Aufbewahrungsfrist.**

- Im zentralen Audit **12 Monate**: die Voreinstellung von `PAPAIA_AUDIT_RETENTION_MONTHS`
  des Kerns (zulässig 6 bis 36 Monate). Kürzer nur, wenn Verantwortlicher und
  Datenschutzbeauftragte Person es festlegen; länger nur mit Begründung im Verzeichnis
  der Verarbeitungstätigkeiten.
- Im Container-Log von `me-web` **höchstens 7 Tage**: Es ist eine Kopie für die Fehlersuche,
  kein Archiv. Der Betrieb begrenzt es mit der Log-Rotation des Docker-Hosts.

Lesen dürfen das zentrale Audit nur Personen mit der Rolle Audit-Prüfung, Namen nur mit
Begründung und zweiter Person (Regel des Kerns).

## Prüfen

| Befehl | Prüft |
|---|---|
| `make check-backup` | Erklärung `docker/me/backup.yaml` passt zur Compose-Datei; `me-web` ohne schreibbare Einbindung |
| `make test` | Schritte des Schemas, Übernahme einer Datenbank von vor der Schemaversionierung, zweites Upgrade, Ablehnung einer neueren Datenbank, Wiederherstellung (SQLite) |
| `make test-postgres` (mit `PREFS_TEST_POSTGRES=<host>:<port>` und `PREFS_TEST_POSTGRES_PASSWORD`) | Dieselben Schritte gegen PostgreSQL; ein übersprungener Test lässt den Lauf scheitern. Läuft in der CI bei jedem Push |
| `make backup-check PROJECT=<name> PORT=<port> [SUBNET=<cidr>] [PYTEST=1]` | Abzug und Einspielen mit den erklärten Befehlen gegen PostgreSQL in einem eigenen Compose-Projekt, Vergleich der Einträge; mit `PYTEST=1` zusätzlich die PostgreSQL-Fälle der Tests. `PORT=0` lässt Docker einen freien Port wählen (so in der CI bei jedem Push). Braucht Docker; das Projekt wird am Ende mit seinen Volumes entfernt |
