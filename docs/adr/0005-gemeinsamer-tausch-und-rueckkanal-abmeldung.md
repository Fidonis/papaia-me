---
adr: 0005
title: Tausch über das Kit, signierte Sitzung, Rückkanal-Abmeldung und Herkunftsprüfung
status: Accepted
date: 2026-11-21
tags:
  - anmeldung
  - haertung
supersedes: null
superseded_by: null
---

# 0005. Tausch über das Kit, signierte Sitzung, Rückkanal-Abmeldung und Herkunftsprüfung

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf Anforderungen der Suite; was sie
bedeuten, steht unter [Requirement references](../requirement-ids.md).

## Kontext

Mein Bereich soll den Token-Tausch und die Abmeldung der Plattform teilen
(ME-30, PLT-29, MF-42, Sicherheit §1.8). Bisher baute der Bereich die
Tauschanfrage selbst, empfing keine Abmeldung des Anmeldedienstes (ADR 0004,
Nr. 8), trug die Sitzungskennung ohne Signatur im Cookie und prüfte bei
schreibenden Anfragen nur das Formular-Token.

## Entscheidung

1. **Tausch über das Kit.** Jede Tauschanfrage baut `papaia_kit.exchange`
   (`audience=<a>`, `scope=aud-<a>`, genau eine Zielgruppe). Das Kit lehnt eine
   Liste, mehrere Namen oder einen nicht registrierten Namen ab, bevor eine
   Anfrage gesendet wird, und prüft die Antwort (eine Zielgruppe, `azp`, `sub`,
   `sid`, `auth_time`, kein Refresh-Token, keine unbekannten Felder). Danach prüft
   der Bereich wie bisher Signatur, Aussteller und Lebensdauer (≤ 300 s). Der
   synchrone Kit-Client läuft in einem Arbeitsfaden; seine Anfragen gehen über
   den HTTP-Client des Bereichs. Abgelehnte Tausche schreiben eine Zeile
   `exchange_rejected`. Der Client authentisiert sich mit seinem Geheimnis
   (`client_secret_basic`), bis der Realm `private_key_jwt` für `papaia-me` anbietet.
2. **Signierte Sitzung.** Das Cookie trägt die zufällige Kennung und deren
   HMAC-SHA-256 unter `ME_SESSION_SECRET`. Ohne Schlüssel mit mindestens 32 Byte
   startet `me-web` nicht; die Meldung nennt nur den Namen der Einstellung.
3. **Rückkanal-Abmeldung.** `POST /auth/backchannel-logout` nimmt das
   Logout-Token nach OpenID Connect Back-Channel Logout 1.0 an und prüft Signatur,
   `iss`, `aud` (genau `papaia-me`), `iat` (höchstens 300 s alt), `exp`, `jti`
   (nur einmal), das Ereignis, kein `nonce` sowie `sub` oder `sid`. Beendet werden
   alle Sitzungen mit diesem `sid` (bzw. alle der Person, wenn nur `sub` genannt
   ist), und die getauschten Tokens der Person werden verworfen. Antwort 200 oder
   400, immer `Cache-Control: no-store`. Die Sitzung merkt sich dafür das `sid` des
   ID-Tokens. Nr. 8 von ADR 0004 ist damit aufgehoben.
4. **Herkunftsprüfung.** Jede schreibende Anfrage (alles außer GET, HEAD, OPTIONS)
   mit `Sec-Fetch-Site` außer `same-origin`/`none` oder mit einem `Origin`, das
   nicht der öffentliche Ursprung des Bereichs ist, wird mit 403 abgelehnt, bevor
   eine Route sie sieht. Fehlen beide Kopfzeilen, bleibt das Formular-Token die
   Kontrolle. Ausgenommen ist nur die Rückkanal-Abmeldung: Sie kommt vom
   Anmeldedienst ohne Cookie, ihr Nachweis ist das Logout-Token.
5. **Protokoll.** Abmelden, Rückkanal-Abmeldung, abgelehnte Rückkanal-Abmeldung
   (sobald die Signatur die Person belegt), abgelehnter Tausch und abgelehnte
   fremde Anfrage schreiben je eine Zeile `papaia.audit/1`, vorher gegen das
   Schema des Kits geprüft, als JSON-Zeile in das Log `papaia.audit`.

## Folgen

- **Positiv**: Ein Tausch mit zwei Zielgruppen verlässt den Bereich nicht; eine
  anderswo beendete Sitzung endet hier sofort statt nach bis zu 300 s; ein
  erratenes oder fremd gesetztes Cookie ohne Signatur gilt nicht; eine Seite
  einer anderen Herkunft kann nichts auslösen.
- **Negativ**: Neue Pflichteinstellung `ME_SESSION_SECRET`. Der Realm des Kerns
  muss die Rückkanal-URL für `papaia-me` eintragen (`http://me-web:8000/auth/backchannel-logout`,
  Sitzung erforderlich); bis dahin gilt weiter das Ende beim Refresh. Die
  Protokollzeilen gehen in das Log; die Zustellung an `papaia-audit` über einen
  Ausgangsspeicher braucht ein Volume und ein Client-Zertifikat, die dieses
  Ticket nicht anlegt. `source_seq` zählt je Prozess.

## Verworfene Alternativen

- **Eigene Tauschanfrage behalten** — zwei Stellen, die Tauschanfragen bauen;
  das Kit ist laut Architektur V-13 die einzige.
- **`SameSite=Strict`** — ein Verweis aus einem anderen Modul öffnete den Bereich
  ohne Sitzung; die Herkunftsprüfung schützt die schreibenden Anfragen ohnehin.
