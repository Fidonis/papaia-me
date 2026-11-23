---
adr: 0002
title: Schlichter Schreibrumpf und verworfene Erweiterungen zur Laufzeit
status: Superseded
date: 2026-11-20
tags:
  - vertrag
supersedes: null
superseded_by: 0003
---

# 0002. Schlichter Schreibrumpf und verworfene Erweiterungen zur Laufzeit

## Kontext

Der Vertrag v1 des Kerns (papaia ADR 0020) beschreibt Schreibrümpfe als
`{"values": {...}}` und `{"fields": {...}}` und verlangt, dass der Bereich einen
Laufzeiteintrag, der die Erklärung erweitert, verwirft und nie anbietet. Die
angeschlossenen Module Flow und Assist nehmen beim Schreiben das Werteobjekt
selbst und lehnen `values` als unbekannten Schlüssel ab. Bisher machte eine
Erweiterung die ganze Gruppe nur lesbar.

## Entscheidung

1. Der Bereich sendet beim Schreiben das reine Werteobjekt, Personen als
   Kennung. Die Form entsteht an einer Stelle (`module_body`); ändern sich die
   Module oder der Vertrag, wird nur sie angepasst.
2. Ein erweiternder oder unlesbarer Laufzeiteintrag wird verworfen; das Feld
   behält seine Erklärung, die Gruppe bleibt schreibbar, die Seite nennt es.
3. Antworten werden in beiden Formen gelesen (Vertrag und Module), siehe
   `docs/vertragsannahmen.md`.

## Folgen

- **Positiv**: Der Bereich arbeitet mit den Modulen, wie sie heute sind; ein
  Modul kann nie mehr anbieten, als es bei der Installation erklärt hat.
- **Negativ**: Der Schreibrumpf weicht vom Vertragstext ab, bis Vertrag oder
  Module angeglichen sind.

## Verworfene Alternativen

- **Vertragsform senden** — beide Module lehnten jede Änderung ab.
- **Gruppe bei Erweiterung sperren** — strenger als der Vertrag und ohne
  Gewinn, weil nur Erklärtes angeboten wird.
