---
adr: 0003
title: Nur die Formen des Vertrags, Personensuche im Modul, aufgezeichnete Antworten
status: Accepted
date: 2026-11-20
tags:
  - vertrag
supersedes: 0002
superseded_by: null
---

# 0003. Nur die Formen des Vertrags, Personensuche im Modul, aufgezeichnete Antworten

## Kontext

ADR 0002 ließ den Bereich die Antworten von Flow und Assist in deren eigenen
Formen lesen (flache Einträge, Kategorien als Abbildung, nackte Optionswerte,
Zeiger mit `/values/`). Der Nachtrag vom 20.11.2026 zum Vertrag des Kerns (papaia ADR 0020) legt
den Vertrag fest: reiner Schreibrumpf, Person als Kennung, Optionswerte als
Zeichenkette, Zahl oder Wahrheitswert, Laufzeitoptionen als Objekte mit Titel,
Pflichttitel in der Zusammenfassung, `not_connected` in der Registry und eine
Personensuche `GET {base_path}/{group}/persons?q=`. Flow und Assist antworten
seitdem in diesen Formen. Eine Person aus `runtime.options` zu wählen, hätte
dem Bereich alle wählbaren Personen ausgeliefert.

## Entscheidung

1. Der Bereich liest nur die Formen des Vertrags; die Sonderwege aus ADR 0002
   entfallen. Was nicht passt, wird weggelassen oder als Fehler des Moduls
   gezeigt, nie geraten.
2. Erklärte Optionen behalten ihren JSON-Typ (`wire`); der Bereich vergleicht als
   Text und schreibt im erklärten Typ.
3. Eine Person wird im Modul gesucht und aus höchstens 20 Treffern als
   Optionsfeld gewählt. Die Suche ist eine Schaltfläche desselben Formulars und
   braucht kein Skript; eingegebene Werte bleiben stehen, die Trefferzahl wird
   über `role="status"` angesagt. Wird das Formular erneut gezeigt (Fehler,
   frische Anmeldung), läuft die Suche noch einmal, damit die gewählte Person
   angeboten bleibt.
4. Die Antworten der Module werden als Kopien ihrer eigenen Aufzeichnungen
   abgespielt (`tests/test_golden_modules.py`); `scripts/check_golden.py`
   prüft die Kopien gegen die in `tests/golden/<modul>/PIN` festgelegten
   Digests und Stände der Quellen.

## Folgen

- **Positiv**: Eine Formänderung in Flow oder Assist bricht einen Test hier
  und dort. Der Bereich erfährt nur Personen, nach denen gesucht wurde, und nur
  `{id, display}`.
- **Negativ**: Ein Modul in der alten Form zeigt Gruppen als ungültig, bis es
  angeglichen ist. Jede Suche ist ein Aufruf des Moduls; die Grenze für
  Suchen setzt das Modul (Flow: 30 je Minute und Person).

## Verworfene Alternativen

- **Beide Formen weiter lesen** — hielte Abweichungen am Leben, die der Vertrag
  ausschließt, und verdeckt Fehler.
- **Suche mit Skript (Vorschläge beim Tippen)** — ginge nicht ohne Skript und
  verursachte viele Aufrufe; die Schaltfläche genügt.
- **Personen über `runtime.options`** — lieferte jedem Aufruf alle wählbaren
  Personen aus.
