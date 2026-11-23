# Messung: `auth_time` nach dem Token-Austausch

Stand: 20.11.2026 (Lauf gegen 09:56 UTC). Gegenstand: Übersteht der Zeitpunkt der
Anmeldung (`auth_time`) den Token-Austausch des Bereichs, und setzt eine frische
Anmeldung (`prompt=login`, `max_age=0`) ihn neu? Davon hängt ab, ob ein Modul eine
sensible Gruppe selbst prüfen kann (Vertrag des Kerns, Abschnitt 2; Konzept 3.6 und 13).

## Ergebnis

| Prüfung | Ergebnis |
|---|---|
| `auth_time` im ausgetauschten Token (Zielgruppe `flow`) | **vorhanden**, gleich dem `auth_time` des ID-Tokens |
| `auth_time` im ausgetauschten Token (Zielgruppe `assist-api`) | **vorhanden**, gleich dem `auth_time` des ID-Tokens |
| Zweite Anmeldung mit `prompt=login&max_age=0` in derselben Sitzung | Anmeldeformular erneut gezeigt und gesendet; `auth_time` im ID-Token um 3 s (Lauf 1) bzw. 5 s (Lauf 2) neuer |
| Ausgetauschtes Token nach der frischen Anmeldung | trägt das **neue** `auth_time` |
| `aud` des ausgetauschten Tokens | genau eine Zielgruppe (`"flow"` bzw. `"assist-api"`), kein `account` |
| `azp` | `papaia-me` |
| Lebensdauer (`exp - iat`) | 300 s |
| `acr` | `"1"` in allen Tokens, auch nach `prompt=login&max_age=0` |
| Austausch mit `scope=aud-flow aud-assist-api` | `400 {"error": "invalid_request", "error_description": "Request not allowed"}` |

Folge: Ein Rückweg über `acr` oder einen eigenen Anspruch ist für Keycloak 26.7.0 nicht
nötig. Module prüfen `auth_time` im ausgetauschten Token (höchstens 300 s alt). `acr`
unterscheidet hier keine frische Anmeldung (bleibt `"1"`) und taugt ohne eine
eingerichtete Stufung (Level of Authentication) nicht als Nachweis.

## Aufbau

- Abbild `quay.io/keycloak/keycloak:26.7.0`,
  Digest `sha256:0f198be292568439d700cdbfb893e69a6009bb43a94a06a945b1d3d506c76b13`,
  Entwicklungsmodus (`start-dev`, http), Funktionen laut Serverinfo:
  `TOKEN_EXCHANGE_STANDARD_V2: true`, `TOKEN_EXCHANGE: false`,
  `TOKEN_EXCHANGE_DELEGATION: false`. Keine Funktion zusätzlich eingeschaltet.
- Eigenes Netz mit `--subnet 10.247.77.0/24`, Port nur auf `127.0.0.1` veröffentlicht.
  Behälter und Netz wurden nach der Messung entfernt.
- Realm `papaia`, angelegt über die Admin-Schnittstelle:
  - Client `papaia-me` mit den Werten der Realm-Vorlage des Kerns (Stand vom
    20.11.2026, vor dem Integrationsstand): vertraulich, Code-Fluss, `pkce.code.challenge.method=S256`,
    `standard.token.exchange.enabled=true`, `access.token.lifespan=300`,
    `fullScopeAllowed=true`; Weiterleitung `http://127.0.0.1/cb`. Ohne Login-Theme und
    ohne Rollen-Mapper.
  - Ressourcen-Clients `flow` und `assist-api` (nur Träger).
  - Testperson `anna` mit Passwort, ohne zweiten Faktor.
  - Zielgruppen-Scopes, optionale Scopes von `papaia-me` und die Ein-Zielgruppe-Richtlinien
    mit dem Code des Kerns selbst: `_sync_token_exchange` aus
    `tools/lib/keycloak_role_sync.py` (Stand vom 20.11.2026), aufgerufen mit
    `{"papaia-me": ["assist-api", "flow"]}`; Ergebnis: 6 Schreibvorgänge.

## Befehle

Geheimnisse lagen nur in einem Arbeitsverzeichnis außerhalb des Repositorys; hier als
Platzhalter.

```sh
docker network create --subnet 10.247.77.0/24 kc-authtime-<n>
docker run -d --name kc-authtime-<n> --network kc-authtime-<n> \
  -p 127.0.0.1:<port>:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=<admin-passwort> \
  quay.io/keycloak/keycloak:26.7.0 start-dev
# Realm, Clients, Person und Austausch-Einrichtung (Admin-Schnittstelle, s. o.)

python3 scripts/live_auth_time.py --base-url http://127.0.0.1:<port> --realm papaia \
  --client-id papaia-me --client-secret-file <datei> --user anna --password-file <datei> \
  --audience flow --second-audience assist-api
python3 scripts/live_auth_time.py --base-url http://127.0.0.1:<port> --realm papaia \
  --client-id papaia-me --client-secret-file <datei> --user anna --password-file <datei> \
  --audience assist-api --second-audience flow --pause 5

docker rm -f kc-authtime-<n>
docker network rm kc-authtime-<n>
```

Das Skript meldet sich ohne Browser an (Code-Fluss mit PKCE, das Anmeldeformular wird
direkt gesendet), tauscht mit `scope=aud-<zielgruppe>` und `audience=<zielgruppe>`,
meldet sich nach einer Pause in derselben Sitzung mit `prompt=login&max_age=0` erneut an,
tauscht erneut und fragt zum Schluss zwei Zielgruppen-Scopes zugleich an. Es gibt nur
Ansprüche aus, keine Tokens; `jti`, `sid` und `session_state` sind geschwärzt.

## Rohdaten

- `docs/messung-auth-time/lauf-1-flow.json` (Zielgruppe `flow`, Pause 3 s)
- `docs/messung-auth-time/lauf-2-assist-api.json` (Zielgruppe `assist-api`, Pause 5 s)

Gemessene Werte (`auth_time` als Unix-Zeit):

| Lauf | erste Anmeldung | Austausch 1 | frische Anmeldung | Austausch 2 |
|---|---|---|---|---|
| 1 (`flow`) | 1795168567 | 1795168567 | 1795168570 | 1795168570 |
| 2 (`assist-api`) | 1795168578 | 1795168578 | 1795168583 | 1795168583 |

Ein dritter Lauf nach einer Formatkorrektur des Skripts (nicht abgelegt) ergab dasselbe
Bild (`auth_time` vorhanden, nach frischer Anmeldung neuer, zwei Zielgruppen `400`).

## Nicht geprüft

- Signaturen wurden für die Messung nicht geprüft (nur die Ansprüche gelesen).
- Ob ein Austausch eines **vor** der frischen Anmeldung ausgestellten Tokens danach das
  alte oder das neue `auth_time` trägt.
- Betrieb mit TLS, mit dem Realm aus der Vorlage des Kerns in voller Form (Themes,
  Rollen-Mapper, Rollen-Sync) und mit einem externen Anmeldedienst.
- Personen mit zweitem Faktor; eine Stufung über `acr` (Level of Authentication) war nicht
  eingerichtet.
- Andere Keycloak-Versionen als 26.7.0.
