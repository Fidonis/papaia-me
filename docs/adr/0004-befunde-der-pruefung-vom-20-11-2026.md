---
adr: 0004
title: Unlesbare Werte, sichere Muster, Vertrauen je Modul und Anmeldung ohne Zustand
status: Accepted
date: 2026-11-20
tags:
  - anmeldung
  - vertrag
  - haertung
supersedes: null
superseded_by: null
---

# 0004. Unlesbare Werte, sichere Muster, Vertrauen je Modul und Anmeldung ohne Zustand

## Kontext

Eine Prüfung des Bereichs vom 20.11.2026 ergab Befunde, die fremde Eingaben
(Deklarationen, Antworten der Module, Anfragen aus dem Netz) gegen den Bereich
oder gegen andere Personen wenden konnten:

- Ein Speichern schrieb `null` über einen Wert, den der Bereich nicht lesen oder
  nicht anbieten konnte (etwa Laufzeitoptionen ohne Titel).
- Ein deklariertes Muster wie `([A-Za-z]+ ?)+` blockierte den einen Arbeitsprozess
  für alle Personen (Rückverfolgung der Python-Regex-Maschine).
- Eine tief verschachtelte JSON-Antwort eines Moduls löste `RecursionError` aus;
  der Export brach für alle Module ab.
- Die Clientbibliothek schrieb jede Anfrage samt Abfrage in das Log, also auch
  den Suchtext einer Personensuche.
- Die CA-Datei eines Moduls galt für die Aufrufe aller Module.
- Ein Step-up galt schon, wenn `auth_time` nur jünger als die frühere Anmeldung
  der Sitzung war, auch wenn die Anmeldung vor dem Step-up lag.
- Begonnene Anmeldungen lagen im Speicher; viele begonnene Anmeldungen konnten die
  einer anderen Person verdrängen.

## Entscheidung

1. **Der eigene Wert des Moduls bleibt.** Ein Feld, das das Formular nicht
   anbieten kann, und ein Feld, dessen gespeicherten Wert der Bereich nicht lesen
   konnte und das die Person leer gelassen hat, wird mit dem Wert zurückgeschrieben,
   den das Modul gesendet hat, unverändert und in seinem JSON-Typ. Gewählt statt
   „Speichern der Gruppe ablehnen“: die Person kann die übrigen Felder weiter
   ändern, und das Modul prüft den eigenen Wert ohnehin.
2. **Muster aus einer sicheren Teilmenge.** Der Bereich liest nur Muster, deren
   Zahl der Wege zu einem vollständigen Treffer bei der Höchstlänge des Felds
   begrenzt ist (höchstens 1 000 000): keine Schleife über einen Teil mit
   Quantor oder Alternative, keine Rückverweise, kein Lookaround, keine
   Inline-Flags, Grenzen bis 1000. Die Regeln stehen im Vertrag des Kerns
   (Abschnitt 1) und gelten dort beim Rendern genauso
   (`src/app/core/pattern.py`, im Kern `pattern_paths`). Ein Text wird nur bis zu
   seiner Höchstlänge gegen ein Muster geprüft; ein Muster außerhalb der
   Teilmenge wird nie ausgeführt, der Wert gilt dann als unpassend.
3. **Verschachtelte Antworten machen nur ein Modul ungültig.** Jede JSON-Antwort
   eines Moduls wird über `parse_json` gelesen; `RecursionError` zählt wie jede
   unlesbare Antwort (`Malformed`): Einstellungen „ungültig“, Export mit Status
   `invalid`, die übrigen Module bleiben vollständig.
4. **Kein Suchtext im Log.** Die Logger `httpx` und `httpcore` schreiben erst ab
   WARNING; die Zugriffszeile des Servers verliert ihre Abfrage (`QueryFilter`).
5. **Vertrauen je Modul.** Jedes Modul hat einen eigenen HTTP-Client mit eigenem
   TLS-Kontext: Plattform-CA und `<modul>.pem` aus dem CA-Ordner, sonst nichts.
6. **Step-up nur mit neuer Anmeldung.** Ein Step-up gilt nur, wenn dieselbe Person
   sich nach dem Beginn des Step-up angemeldet hat (`auth_time` ≥ Beginn, sekundengenau)
   und die Anmeldung jünger als die frühere der Sitzung ist.
7. **Begonnene Anmeldungen im versiegelten Cookie.** Verifier, Nonce, Ziel und
   Beginn liegen verschlüsselt und authentisiert (Fernet, Schlüssel nur im
   Prozess) in einem Cookie je Anmeldung, dessen Name aus dem `state` abgeleitet
   ist; der Bereich hält dazwischen nichts. Ein Browser hält höchstens vier
   begonnene Anmeldungen, ältere werden gelöscht. Damit kann niemand die Anmeldung
   einer anderen Person verdrängen. Gewählt statt Grenzen je Client-IP: hinter dem
   Proxy der Plattform sähe der Bereich alle Personen unter einer Adresse.
8. **Kein Back-Channel-Logout** (aufgehoben durch ADR 0005). Der Bereich beendet beim Abmelden die Sitzung beim
   Anbieter, empfängt aber keine Abmeldung des Anbieters. Eine anderswo beendete
   Sitzung endet hier, sobald ihr Refresh abgelehnt wird, spätestens nach der
   Lebensdauer des Zugriffstokens (300 s). Die Zusage im Quelltext ist entfernt;
   ein Empfang bräuchte einen eigenen Endpunkt, Sitzungen je `sid` und eine
   Einstellung am Client im Realm des Kerns.

## Folgen

- **Positiv**: Kein Datenverlust durch Speichern; kein Muster und keine Antwort
  eines Moduls hält den Bereich für andere auf; ein Modul kann sich nicht als
  anderes ausgeben, auch nicht mit eigener CA; der Speicher wächst nicht mit
  begonnenen Anmeldungen.
- **Negativ**: Autorinnen und Autoren von Modulen können nicht jedes Muster
  verwenden (`(\d+\.){3}\d+` wird zu `\d+\.\d+\.\d+\.\d+`). Ein Neustart beendet
  begonnene Anmeldungen (wie bisher). Eine anderswo beendete Sitzung bleibt hier
  bis zu 300 s gültig.
- Geprüft gegen Stellvertreter (Anbieter, Module) und einen lokalen
  TLS-Server, nicht auf einem Live-System.

## Verworfene Alternativen

- **Eine Regex-Maschine ohne Rückverfolgung (`google-re2`)** — eine native
  Abhängigkeit mehr im Abbild und eine zweite Mundart für Modulautoren, die vom
  Kern beim Rendern nicht gleich geprüft würde; die Teilmenge gilt in Kern und
  Bereich mit demselben Code, ohne Abhängigkeit.
- **Speichern der Gruppe ablehnen, solange ein Feld unlesbar ist** — sperrt die
  Person bei jeder Abweichung eines Moduls aus der ganzen Gruppe aus.
- **Begonnene Anmeldungen je Client-IP begrenzen** — hinter dem Proxy teilen sich
  alle Personen eine Adresse.
