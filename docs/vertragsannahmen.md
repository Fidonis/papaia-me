# Vertragsannahmen

Formen, die Abschnitt 3 des Konzepts `konzept-persoenliche-einstellungen.md`
(Vertrag v1) nicht wörtlich festlegt und die dieses Repository entschieden
hat. Sie sind beim Zusammenführen mit dem Kern (Schema und Render-Schritt) und
mit den Modulen abzugleichen. Stand: 20.11.2026.

## Registry

- Datei `$PAPAIA_CONFIG_DIR/personal-settings/registry.yaml`, nur gelesen,
  bei Änderung (mtime, Größe) neu eingelesen.
- Form: `{api: 1, modules: [<Abschnitt>], not_connected: [{id, title, hint}]}`.
  Ein Abschnitt darf zusätzlich in `personal_settings:` eingehüllt sein.
- `endpoint: {service, base_path, audience, port?}`; `port` fehlt → 8080.
  Aufruf `http://<service>:<port><base_path>`; Dienstname und Pfade werden
  streng geprüft (kein Schema, kein `..`, kein `//`).
- Ein ungültiger Abschnitt wird übersprungen und benannt; doppelte Modulnamen:
  der erste gilt.
- Unbekannter Feldtyp → Gruppe nur lesbar. `api` ≠ 1 → Modul nur lesbar.
- `person` ist immer eine Auswahl aus Laufzeitoptionen des Moduls (keine
  Verzeichnissuche durch den Bereich).

## Modul-API

- `GET {base_path}` → `{contract: 1, groups: {<id>: {values, etag, runtime}}}`.
- `runtime: {options: {<key>: [<wert> | {value, title}]}, bounds: {<key>:
  {min, max, max_length, max_days}}}`. Optionen müssen Teilmenge der
  erklärten sein (Titel aus der Erklärung); Felder mit `options: runtime`
  nehmen nur schlichte Werte. Grenzen nur enger. Jede Erweiterung macht die
  Gruppe nur lesbar.
- `PUT {base_path}/{group}` mit Rumpf `{values}` und `If-Match: <etag>`
  wörtlich; Antwort `{values, etag}`. Gesendet wird die Version, die die
  Person gesehen hat (verstecktes Feld `_etag`).
- 422: `{errors: [{pointer: "/values/<key>", code}]}`; unbekannte Codes werden
  mit Code angezeigt.
- 403 `{code: "step_up_required"}` → erneute Anmeldung mit `prompt=login`,
  `max_age=0`; Eingaben bleiben in der Sitzung erhalten.
- Sammlungen: `GET {base_path}/{group}/items` → `{items: [{id, state, values,
  etag?}], runtime}`; `POST …/items` mit `{values}`; `POST
  …/items/{id}/{operation}` mit `{values}` und `If-Match`, falls `etag`
  vorhanden. `renew` sendet nur die Datumsfelder.
- `state` eines Eintrags: `active`, `ended`, `scheduled`.
- `time_range` ist `{from, to}` als `HH:MM`; `date` ist `YYYY-MM-DD`;
  `max_days` heißt: zwischen heute und heute + N.
- Zusammenfassung `GET {data.summary}` → `{categories: [{id, title, count}]}`.
- Export `GET {data.export}` → JSON, höchstens 16 MiB je Modul.
- Ein 403 ohne `step_up_required` beim Lesen: Modul wird überall ausgeblendet.

## Bereich

- Sitzung serverseitig im Speicher (ein Prozess); Cookie mit 32 Zufallsbytes,
  `HttpOnly`, `Secure`, `SameSite=Lax`. Abweichung vom „signierten Cookie“ des
  Konzepts, weil der Auftrag Tokens nie im Browser zulässt.
- Endpunkte des Anmeldedienstes werden aus dem Aussteller abgeleitet
  (Keycloak-Pfade), keine Discovery.
- Kein htmx und kein Alpine.js: die Richtlinie für Inhalte verbietet `eval`
  und Inline-Skripte; jede Aktion ist ein Formular. Einziges Skript ist
  `theme.js`.
- ZIP: `index.json` mit `complete: false`, `modules: [{module, title, status,
  erasure}]` (`status`: `included`, `unreachable`, `too_large`, `invalid`,
  `none`) und `not_connected`; je Modul `<modul>.json`.
