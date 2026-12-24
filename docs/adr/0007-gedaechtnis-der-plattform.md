---
adr: 0007
title: Das Gedächtnis der Plattform bekommt eine eigene Seite neben dem Vertrag
status: Proposed
date: 2026-12-24
tags:
  - gedaechtnis
  - vertrag
supersedes: null
superseded_by: null
---

# 0007. Das Gedächtnis der Plattform bekommt eine eigene Seite neben dem Vertrag

## Kontext

Der Kern führt mit dem Dienst `papaia-memory` (Kernprofil `memory`, ADR 0050 des Kerns) ein
Gedächtnis für Personen, Teams und das Unternehmen. Er erklärt sich wie jedes Modul nach
Version 2 des Vertrags, bietet aber mehr, als der Vertrag kennt: die Vorschau auf das, was ein
Modell liest, Vorschläge, gemeinsame Einträge mit zweiter Person. Bisher galt: keine Sonderwege
neben dem Vertrag ([ADR 0003](0003-vertragsformen-ohne-sonderwege.md)).

## Entscheidung

- Adresse, Basispfad und Audience kommen wie immer nur aus dem Katalogeintrag, den die Erklärung
  nennt; es gibt keine neue Umgebungsvariable. Erkannt wird der Dienst an seinem Modulnamen und
  seiner Audience (`app/core/memory_place.py`), nicht an einer Einstellung.
- Die Wege neben dem Vertrag stehen an einer Stelle (`app/core/platform_memory.py`) und laufen
  über denselben Modul-Client: getauschter Ausweis, Grenzen, Kennung des Aufrufs, Audit-Zeile.
- Die Seiten gibt es nur, solange der Kern den Dienst anbietet. Ohne ihn passt keine ihrer
  Adressen, und `/memory` ist unverändert die Seite des Assistant-Gedächtnisses.
- Eine Antwort außerhalb ihrer Form wird ganz abgelehnt, nie teilweise gezeigt.
- Der Name `papaia-memory` fehlt noch im Namensregister des eingebundenen Kits. Mein Bereich
  prüft Audiences nicht gegen dieses Register, sondern gegen den Katalog; daran ändert sich für
  kein Modul etwas.

## Folgen

- Eine Änderung der Wege des Dienstes betrifft genau ein Modul und seinen Stellvertreter in den
  Tests (`tests/standins/platform_memory.py`).
- Nimmt der Vertrag Vorschau und Vorschläge später auf, entfällt der Sonderweg.
