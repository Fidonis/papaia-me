# Vertragsannahmen

Abgleich mit dem Vertrag des Kerns. Seine Nummer ist papaia ADR 0020; er gilt
ab Vertragsgeneration 8 (`personal_settings:` gültig, `me-web` und `prefs`
anbindbar). Stand des Kerns: Zweig `releases/1.10.0` des Repositorys `papaia`,
Commit `6daa1209bb7a`. Vertragstext und Schema der Erklärungen liegen im Kit
(ADR 0006); Flow und Assist sprechen die Formen des Vertrags, der Bereich hat
keine Sonderformen mehr (ADR 0003). Stand: 23.11.2026.

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf Anforderungen der Suite; was sie
bedeuten, steht unter [Requirement references](requirement-ids.md).

## Ein Stand des Kerns

`tests/golden/core/` hält eine gepinnte Kopie von papaia ADR 0020 aus diesem
Stand; der Eintrag nennt die Generation, ab der `me-web` anbindbar ist.
`scripts/check_golden.py` prüft ihre Prüfsumme und dass alle Kopien eines
Nachbarn aus einem Commit stammen; `scripts/check_contract.py` (Teil von
`make lint`) prüft:

- der Eintrag trägt seine Nummer und nennt genau eine Generation;
- die gepinnten Manifeste von Flow und Assist führen `personal_settings:` unter
  derselben Generation und verlangen mindestens diese;
- dieses Dokument nennt Generation, Nummer und den gepinnten Commit; keine
  Datei dieses Repositorys nennt eine andere Nummer oder Generation oder die
  früheren Verweise auf den Vertrag (Nummer, Zweig und Datei vor dem
  Integrationsstand).

Mit `make check-contract CORE=<Checkout des Kerns>` liest die Prüfung zusätzlich
die Generationstabelle `ADDON_API` des Kerns am gepinnten Commit: genau eine
Generation nennt `personal_settings:` und `me-web`, es ist dieselbe, und sie
verweist auf denselben Eintrag. Die Tabelle wird nicht kopiert, weil ihr
Wortlaut Produkte nennt, die dieses Repository nicht nennt.

Ein neuer Stand des Kerns wird mit
`scripts/check_golden.py --update --core <Checkout>` übernommen; danach
werden Commit und, falls geändert, Generation und Nummer hier angepasst.

## Übernommen aus dem Vertrag des Kerns

- **Registry** (Vertrag 1.3): `{registry: 1, api: {min, current}, digest,
  modules: [...]}`, als JSON geschrieben; gelesen wird zuerst als JSON, dann als
  YAML. Ein anderes `registry`-Format: kein Modul wird gezeigt. `declared_by`
  wird nicht ausgewertet.
- **Endpunkt**: `{service, scheme, port, base_path, audience}`; `scheme` ist
  `http` (Standard) oder `https`. Aufruf `<scheme>://<service>:<port><base_path>`.
  Ohne `port` (nur handgeschriebene Dateien) gilt 8080.
- **Datei**: `ME_REGISTRY_FILE` (im Abbild `/registry/registry.yaml`), sonst
  `$PAPAIA_CONFIG_DIR/personal-settings/registry.yaml`.
- **Token-Tausch** (Vertrag 2): `audience=<audience>` und `scope=aud-<audience>`
  zusammen. Das ausgestellte Token muss genau eine Zielgruppe tragen (auch
  `account` daneben wird abgelehnt), `azp=papaia-me`, `sub` der Person,
  Lebensdauer ≤ 300 s, gültige Signatur.
- **Anmeldedienst**: `OIDC_ISSUER`, `OIDC_AUTH_URL`, `OIDC_TOKEN_URL`,
  `OIDC_JWKS_URL` wie im Profil `me`; fehlende Endpunkte werden aus dem
  Aussteller abgeleitet. Abbild hört auf Port 8000 und veröffentlicht keinen
  Port am Host; erreichbar nur über den Rand (MF-50 Nr. 6).
- **`time_range`**: `{start, end}` als `HH:MM`; ein Ende vor dem Beginn geht
  über Mitternacht.
- **Laufzeit**: ein Eintrag in `runtime.options` oder `runtime.bounds`, der die
  Erklärung erweitert oder nicht lesbar ist, wird verworfen und nie angeboten;
  das Feld behält seine Erklärung, die Gruppe bleibt schreibbar, ein Hinweis
  nennt es. Höchstens 64 Optionen.
- **Optionswerte** (Vertrag 1.1): Zeichenkette nach
  `^[a-z0-9/][a-z0-9_./-]{0,254}$`, ganze Zahl (±2^53−1) oder Wahrheitswert; alle
  Optionen eines Felds haben denselben Typ, ein Standardwert ebenfalls. Der
  Bereich vergleicht als Text und schreibt im erklärten Typ zurück (Stufen von
  Assist als Zahl, Ordner von Flow wie `/sales`).
- **Laufzeitoptionen** (Vertrag 3.1) sind Objekte `{value, title?}`; ein
  nackter Wert gilt als Erweiterung. Bei `options: runtime` ist `title` Pflicht.
  Ein `boolean` wird mit `[{"value": false}]` auf einen Wert festgelegt und ist
  dann gesperrt.
- **Schreibrumpf** (Vertrag 3.2, 3.3): das reine Objekt der Werte bzw. Felder,
  eine Person als Kennung (Zeichenkette); gelesen wird eine Person als
  `{id, display}`. Die Form entsteht an einer Stelle (`module_body`).
- **Fehler** (Vertrag 3.4): `contract_code` vor `code`. Feldfehler zeigen mit
  `/<key>[/<index>]` in den reinen Rumpf; ihre Codes (`required`,
  `unknown_key`, `wrong_type`, `not_an_option`, `duplicate`, `out_of_range`,
  `too_long`, `pattern_mismatch`, `invalid_time`, `invalid_date`,
  `unknown_person`) übersetzt der eigene Katalog; andere erscheinen mit Code und
  der `message` des Moduls als reiner Text. `module_code` wird nicht gebraucht.
  `412 stale` und `428 precondition_required` laden neu; `405`/`409
  not_allowed_now` meldet, dass der Schritt nicht zum Stand passt;
  `403 step_up_required` führt durch eine frische Anmeldung (`max_age=300`);
  beim Export gilt die Antwort ebenso (Status `step_up_required` in `index.json`).
- **Sammlungen** (Vertrag 3.3): Die Gruppenantwort trägt `{etag, count,
  runtime}`, die Einträge kommen aus `GET …/{group}/items`. Ein Eintrag hat
  `id` (Zeichenkette, `^[A-Za-z0-9_-]{1,64}$`), `state` (`active`, `ended`,
  `expired`), `fields`, `etag` und `operations`; andere Einträge werden
  weggelassen, eigene Schlüssel des Moduls (Flow: `role`, `renews`) übergangen.
  Die Operationen gehören zur Gruppe der Erklärung. Anlegen sendet einen
  `Idempotency-Key` je Formular, eine Operation `If-Match` mit dem Eintrags-`etag`
  und einen `Idempotency-Key`.
- **Person wählen** (Vertrag 3.3): `GET …/{group}/persons?q=` mit 2 bis 64
  Zeichen; höchstens 20 Einträge aus genau `{id, display}` werden gezeigt, der
  Rest verworfen. Das Formular sucht ohne Skript über eine eigene Schaltfläche
  (`_action=search:<key>`) und zeigt die Treffer als Optionsfelder; die Zahl der
  Treffer steht in einem Bereich mit `role="status"`. `429 rate_limited` wird
  höflich gemeldet. Der Bereich führt kein Verzeichnis.
- **Zusammenfassung** (Vertrag 3.5): `categories` als Liste mit `id`, `title`
  (Pflicht) und `count`; eine Kategorie ohne Titel wird weggelassen.
- **`not_connected`** (Vertrag 1.3): schreibt der Kern in die Registry; ohne
  den Schlüssel sagt die Seite „Meine Daten“, dass keine Liste vorliegt.

- **Transport** (Vertrag 3, „Transport“): Aufrufe an Module laufen über einen
  eigenen Client je Modul ohne Weiterleitungen. Bei `https` werden Zertifikat und
  Name gegen die Plattform-CA (`ME_MODULE_CA_FILE`, sonst `SSL_CERT_FILE`) und die
  öffentliche CA-Datei genau dieses Moduls (`ME_MODULE_CA_DIR`, Standard
  `module-ca/` neben der Registry, `<modul>.pem`) geprüft, nie gegen die CA eines
  anderen Moduls (ADR 0004); eine Datei mit Schlüssel wird übergangen. Fehlt beides, gilt der Speicher des Systems. `http`
  nur, wenn erklärt, und nie unter `PAPAIA_SECURITY_PROFILE=kritis`
  (`ME_SECURITY_PROFILE` darf nur strenger sein); dann gilt das Modul als nicht
  erreichbar.
- **Namen von Personen**: `display` ist ein Name, nie eine E-Mail-Adresse;
  ohne Namen `Person <8 Zeichen der Kennung>` (Vertrag 3.3).

## Aufgezeichnete Antworten der Module

`tests/golden/flow/` und `tests/golden/assist/` sind bytegleiche Kopien der
Aufzeichnungen, die Flow (`packages/flow-services/tests/golden/personal-settings/`)
auf seinen eigenen Routen schreibt, und der Erklärungen beider Module
(`personal_settings:` in `deploy/papaia-addon/papaia-app.yaml` von Flow und von
Assist). `tests/test_golden_modules.py` liest beide Erklärungen (Assist mit
Vertragsversion 2, Adresse und Audience aus seinem `exposes:`-Eintrag der Art
`me`) und spielt die Aufzeichnungen von Flow gegen den Modul-Client ab: Der
Bereich muss genau die aufgezeichnete Anfrage senden und die Antwort verstehen.
Von Assist liegt die Übersicht „Meine Daten" in Version 2 vor
(`tests/golden/personal-settings/v2-summary.json` dort, hier `summary.json`);
dazu seine Vollmachten (`delegations.json`, `delegation-revoke-204.json`,
`delegation-revoke-404.json`). Seine übrigen Antworten zeichnet Assist nur auf den
Routen der Version 1 auf, sie werden erst kopiert, wenn Assist sie in Version 2
aufzeichnet.
`tests/test_purpose_retention.py` verlangt von jedem Modul, dessen Erklärung
hier liegt und eine Übersicht erklärt, eine aufgezeichnete Übersicht, in der
jede Kategorie Zweck und Aufbewahrung auf Deutsch und Englisch nennt (ME-09-A1);
eine Kopie ohne diese Angaben lässt den Lauf scheitern. Dieselbe Datei spielt
die Vollmachten von Flow ab (`delegations.json`, `delegation-revoke-200.json`,
`delegation-revoke-404.json`): Entziehen je Zweck ohne frische Anmeldung, ohne
Body, mit genau einer Audit-Zeile (ME-14-A2, ME-14-A5), und ebenso die von
Assist. Beide Halter führen die Vollmachten unter `/api/v1/me/delegations` an dem
Dienst ihres `me`-Eintrags; der Kit-Vertrag nennt dafür keinen Pfad, und aus dem
erklärten Basispfad leitet der Bereich ihn nicht ab (Assist erklärt `/api/v2/me`). Eine Kopie der Registry des Kerns gibt es nicht: Der Kern
(`releases/1.10.0`) rendert `personal-settings/registry.yaml` noch nicht, und
die frühere Quelle lag auf einem abgelösten Entwurfszweig des Kerns. Jedes Verzeichnis `tests/golden/<modul>/` trägt eine Datei `PIN`:
je Kopie eine Zeile mit SHA-256 der Kopie, Dateiname und festgelegtem Stand der
Quelle (`<repository>@<commit>:<pfad>`). `make check-golden` (Teil von
`make lint` und damit Pflichtschritt der CI) prüft ohne Nachbar-Checkout, dass
jede Kopie gepinnt ist und ihrem Digest entspricht; eine veränderte Kopie lässt
den Lauf scheitern. Mit `FLOW=…`, `ASSIST=…` oder `CORE=…` (Git-Checkout des
Moduls) liest die Prüfung zusätzlich jede gepinnte Datei am gepinnten Commit und
vergleicht sie mit dem Pin; Arbeitsbaum und ausgecheckter Zweig des Checkouts
spielen keine Rolle. `python scripts/check_golden.py --update --flow DIR`
übernimmt die Dateien vom `HEAD`-Commit des Checkouts und schreibt Kopien und
Pins neu. Die Aufzeichnungen entstanden über die Test-Apps der Module, nicht auf
einem laufenden System.

## Eigene Ergänzungen

- Sitzung serverseitig im Speicher (ADR 0001); Abweichung vom „signierten
  Cookie“ des Konzepts.
- ZIP: `index.json` mit `complete: false`, `modules: [{module, title, status,
  erasure}]` (`status`: `included`, `unreachable`, `too_large`, `invalid`,
  `none`) und `not_connected`; je Modul `<modul>.json`.
- Frische Anmeldung: Keycloak 26.7.0 überträgt `auth_time` in das getauschte
  Token, `prompt=login&max_age=0` setzt es neu (Messung:
  `docs/messung-auth-time-token-austausch.md`). Ein Rückweg ist nicht nötig.
- **Muster und Endpunkte wie im Kern** (ADR 0004): `pattern` nur aus der sicheren
  Teilmenge des Vertrags (Abschnitt 1), geprüft beim Lesen der Registry und vor
  jedem Abgleich; `service` ist ein DNS-Label, Pfade ohne `~` und ohne Segment, das
  mit einem Punkt beginnt; bis zu 64 Einstellungen je Gruppe.
