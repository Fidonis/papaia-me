---
adr: 0001
title: Sitzung serverseitig, ein Token je Modul, keine Skriptbibliothek
status: Accepted
date: 2026-11-20
tags:
  - anmeldung
  - oberflaeche
supersedes: null
superseded_by: null
---

# 0001. Sitzung serverseitig, ein Token je Modul, keine Skriptbibliothek

## Kontext

Variante A des Konzepts (Entscheidung vom 20.11.2026): eigenes Modul, das
nichts speichert. Der Bereich spricht mit mehreren Modulen im Namen einer
Person. Tokens dürfen den Browser nie erreichen; ein Modul darf kein Token
erhalten, das auch bei einem anderen Modul gilt. Die Seiten müssen ohne
JavaScript funktionieren.

## Entscheidung

1. Die Sitzung liegt im Speicher des Dienstes; der Browser hält nur einen
   zufälligen Schlüssel. Der Dienst läuft mit einem Prozess.
   Begonnene Anmeldungen liegen dagegen versiegelt beim Browser (ADR 0004).
2. Für jedes Modul wird das Token des Bereichs per Token Exchange gegen ein
   Token mit genau der Zielgruppe des Moduls getauscht. Vor der Nutzung prüft
   der Bereich Aussteller, Zielgruppe, `azp`, `sub`, Lebensdauer (≤ 300 s) und
   Signatur. Tokens werden je Sitzung und Zielgruppe bis kurz vor Ablauf
   wiederverwendet.
3. Keine Skriptbibliothek. Jede Aktion ist ein Formular; einzige Datei ist
   `theme.js` für das Farbschema. Die Richtlinie für Inhalte erlaubt keine
   Inline-Skripte.

## Folgen

- **Positiv**: Kein Token im Browser; ein abgefangenes Modultoken gilt nur
  bei einem Modul und kurz. Seiten funktionieren mit Tastatur und ohne
  JavaScript.
- **Negativ**: Ein Neustart beendet alle Sitzungen; mehrere Instanzen
  bräuchten einen gemeinsamen Sitzungsspeicher. Umsortieren in Listen braucht
  einen Seitenaufruf je Schritt.

## Verworfene Alternativen

- **Signierter Cookie mit Tokens** — Tokens lägen im Browser.
- **Ein Token mit allen Zielgruppen** — jedes Modul könnte es bei jedem
  anderen vorlegen.
- **htmx und Alpine.js wie in den Schwester-Repositories** — Alpine.js
  braucht `unsafe-eval`; für die Formulare dieses Bereichs genügt HTML.
