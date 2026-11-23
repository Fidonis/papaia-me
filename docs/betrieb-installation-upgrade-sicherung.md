# Installation, Upgrade und Sicherung (Betrieb)

Diese Seite richtet sich an den Betrieb. Sie beschreibt, was Mein Bereich (`me-web`) und
der Einstellungsdienst `prefs` bei Installation, Upgrade, Sicherung und Wiederherstellung
tun und was dabei für die Personen gilt. Die Schritte selbst führt der Installer des Kerns
aus (Profil `me`); dessen öffentliche Anleitung beschreibt Aktivieren, Adresse und
Deaktivieren.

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

## Upgrade

- **Schema von `prefs-db`.** `prefs` bringt die Datenbank beim Start auf den Stand seiner
  Version: nummerierte Schritte, jeder genau einmal, alle in einem Vorgang; jeder Schritt
  wird in `prefs_schema` vermerkt. Schlägt ein Schritt fehl, bleibt die Datenbank, wie sie
  war, und `prefs` startet nicht. Eine Datenbank von Version 0.1.0 (ohne Vermerk) wird mit
  ihren Einträgen übernommen.
- **Zweites Upgrade auf dieselbe Version** ändert nichts.
- **Datenbank einer neueren Version** (zum Beispiel nach dem Zurückgehen auf ein älteres
  Image ohne Wiederherstellung) wird nicht verwendet: `prefs` startet nicht und nennt
  den Schemastand. Abhilfe: das Image der Version starten, die die Datenbank geschrieben
  hat, oder den Wiederherstellungspunkt vor dem Upgrade einspielen.
- **Upgrade von Mein Bereich allein** (auch auf eine Fehlerbehebungsversion) startet
  `me-web` neu. Folge: Alle Personen sind abgemeldet. Keine Einstellung geht verloren.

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

## Prüfen

| Befehl | Prüft |
|---|---|
| `make check-backup` | Erklärung `docker/me/backup.yaml` passt zur Compose-Datei; `me-web` ohne schreibbare Einbindung |
| `make test` | Schritte des Schemas, Übernahme von 0.1.0, zweites Upgrade, Ablehnung einer neueren Datenbank, Wiederherstellung (SQLite) |
| `make test-postgres` (mit `PREFS_TEST_POSTGRES=<host>:<port>` und `PREFS_TEST_POSTGRES_PASSWORD`) | Dieselben Schritte gegen PostgreSQL; ein übersprungener Test lässt den Lauf scheitern. Läuft in der CI bei jedem Push |
| `make backup-check PROJECT=<name> PORT=<port> [SUBNET=<cidr>] [PYTEST=1]` | Abzug und Einspielen mit den erklärten Befehlen gegen PostgreSQL in einem eigenen Compose-Projekt, Vergleich der Einträge; mit `PYTEST=1` zusätzlich die PostgreSQL-Fälle der Tests. `PORT=0` lässt Docker einen freien Port wählen (so in der CI bei jedem Push). Braucht Docker; das Projekt wird am Ende mit seinen Volumes entfernt |
