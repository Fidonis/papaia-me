# Vertragsannahmen

Abgleich mit dem Vertrag v1 des Kerns (`docs/personal-settings-contract.md`,
ADR 0015 im Repository `papaia`, Zweig `feat/personal-settings`) und mit den
Formen, die Flow und Assist tatsächlich sprechen. Stand: 20.11.2026.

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
  Aussteller abgeleitet. Abbild hört auf Port 8000 (veröffentlicht als 8130).
- **`time_range`**: `{start, end}` als `HH:MM`; ein Ende vor dem Beginn geht
  über Mitternacht.
- **Laufzeit**: ein Eintrag in `runtime.options` oder `runtime.bounds`, der die
  Erklärung erweitert oder nicht lesbar ist, wird verworfen und nie angeboten;
  das Feld behält seine Erklärung, die Gruppe bleibt schreibbar, ein Hinweis
  nennt es. Höchstens 64 Optionen.
- **Fehler**: `code` aus dem eigenen Katalog übersetzt (`required`,
  `unknown_key`, `wrong_type`, `not_an_option`, `duplicate`, `out_of_range`,
  `too_long`, `pattern_mismatch`, `invalid_time`, `invalid_date`,
  `unknown_person`); unbekannte Codes erscheinen mit Code und, falls vorhanden,
  der `message` des Moduls als reiner Text. `412 stale` und `428
  precondition_required` laden neu; `409 not_allowed_now` meldet, dass der
  Schritt nicht zum Stand des Eintrags passt.
- **Sammlungen**: `items` mit `id` (`^[A-Za-z0-9_-]{1,64}$`), `state`
  (`active`, `ended`, `expired`), `fields`, `etag`, `operations`; nur die
  Operationen, die ein Eintrag gerade erlaubt, werden angeboten. Personen werden
  als `{id, display}` gelesen. Anlegen sendet einen `Idempotency-Key` je
  dargestelltem Formular.

## Angepasst an die angeschlossenen Module

Abweichungen vom Vertragstext, weil Flow und Assist so antworten; beim
Zusammenführen zu klären:

- **Schreibrumpf**: Vertrag 3.2 und 3.3 nennen `{"values": {...}}` und
  `{"fields": {...}}`. Flow und Assist nehmen das Werteobjekt selbst und lehnen
  `values` als unbekannten Schlüssel ab. Der Bereich sendet daher das reine
  Objekt; die Form steht an einer Stelle (`module_body` in
  `src/app/core/modules.py`).
- **Person beim Schreiben**: Vertrag 1.1 nennt `{"id": "<sub>"}`; Flow nimmt die
  Kennung als Zeichenkette. Der Bereich sendet die Zeichenkette.
- **Zeiger**: `/values/<key>`, `/fields/<key>` und `/<key>`, jeweils mit
  optionalem Index, benennen das Feld.
- **Fehlerform von Flow**: Problemantwort mit Modulcode in `code` und dem
  Vertragscode in `contract_code`; der Bereich nimmt `contract_code` vor `code`.
  Codes von Flow (`unknown_field`, `invalid_type`, `not_offered`,
  `invalid_format`) und Assist (`ASSIST-SETTINGS-NOT-OFFERED`, …) werden auf den
  eigenen Katalog abgebildet.
- **`step_up_required`** gilt aus `code` oder `contract_code`; `max_age` (Assist)
  oder `max_age_s` (Flow) werden nicht gebraucht, weil der Bereich immer mit
  `max_age=0` neu anmeldet.
- **Sammlungen von Flow**: die Gruppenantwort trägt `{kind, items, etag,
  runtime}`; Einträge sind flach (`id` als Zahl, Felder neben `id`, ohne
  `state` und Eintrags-`etag`). Der Bereich nimmt mitgelieferte `items`, sonst
  liest er die Items-Route; fehlender `state` heißt `active`; ohne Eintrags-`etag`
  wird kein `If-Match` gesendet.
- **Optionswerte von Assist**: Laufzeitoptionen als Zahlen (Stufen) oder
  Wahrheitswerte werden als Text verglichen und beim Schreiben im Typ
  zurückgegeben, den das Modul nannte. Ein `boolean` kann über
  `runtime.options` (`[false]`) auf einen Wert festgelegt werden; das Feld ist
  dann gesperrt.
- **Zusammenfassung**: `categories` als Liste oder als Abbildung
  `{<kategorie>: <anzahl>}` (Assist); ohne `title` wird die Kennung gezeigt.

## Eigene Ergänzungen

- `not_connected: [{id, title, hint}]` in der Registry (Dienste ohne
  Anschluss). Der Kern schreibt den Schlüssel noch nicht; ohne ihn sagt die
  Seite „Meine Daten“, dass keine Liste vorliegt und die Übersicht trotzdem
  unvollständig sein kann.
- Eine Person kann nur aus `runtime.options` des Moduls gewählt werden. Der
  Vertrag sieht eine Auswahl aus dem Verzeichnis vor; eine Verzeichnissuche hat
  der Bereich noch nicht. Ohne Laufzeitoptionen ist das Feld gesperrt.
- Sitzung serverseitig im Speicher (ADR 0001); Abweichung vom „signierten
  Cookie“ des Konzepts.
- ZIP: `index.json` mit `complete: false`, `modules: [{module, title, status,
  erasure}]` (`status`: `included`, `unreachable`, `too_large`, `invalid`,
  `none`) und `not_connected`; je Modul `<modul>.json`.
