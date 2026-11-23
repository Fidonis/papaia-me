---
adr: 0006
title: Erklärungsvertrag Version 2 aus dem Kit, Module aus dem Katalog
status: Accepted
date: 2026-11-21
tags:
  - vertrag
  - registry
supersedes: null
superseded_by: null
---

# 0006. Erklärungsvertrag Version 2 aus dem Kit, Module aus dem Katalog

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf Anforderungen der Suite; was sie
bedeuten, steht unter [Requirement references](../requirement-ids.md).

## Kontext

Version 2 des Erklärungsvertrags (Schema `me-contract.v2.schema.json`,
Vertragstext `contract/me-contract.md` und Testvektoren) liegt im Plattform-Kit.
Mein Bereich kannte bisher nur Version 1 und nahm Adresse und Audience aus der
Erklärung selbst. Welche Module es gibt, steht im Plattformkatalog
`platform/services.json`, den der Kern rendert und nur lesend einhängt.

## Entscheidung

- Mein Bereich bindet das Kit als Release mit Prüfsumme ein (`kit.lock`,
  `uv.lock`) und prüft Erklärungen der Version 2 gegen das Schema des Kits.
  Eine eigene Kopie von Schema oder Vertragstext gibt es nicht.
- Version 1 und Version 2 laufen nebeneinander (`API_MIN = 1`,
  `API_CURRENT = 2`). Eine höhere Version wird nur lesend gezeigt.
- Ab Version 2 nennt die Erklärung in `exposes` ihren Katalogeintrag der Art
  `me`; Adresse, Basispfad und Audience kommen nur von dort. Ohne Eintrag
  erscheint das Modul nicht, ein Eintrag ohne Erklärung ebenso wenig. Der
  Eintrag muss dem erklärenden Add-on gehören (`provider`, außer bei einem
  Kernprofil `core:<profil>`), und zwei Erklärungen dürfen nicht denselben
  Eintrag nennen; sonst wird die spätere bei `/exposes` abgelehnt. Der
  Katalog wird mit dem Leser des Kits gelesen (Schema, `content_hash`, letzter
  gültiger Stand).
- Eine abgelehnte Erklärung wird mit Dateiname und JSON Pointer protokolliert;
  eine unlesbare Registry lässt den letzten gültigen Stand stehen.
- Schreiben in Version 2: `If-Match`, `Idempotency-Key` als UUID,
  `X-Papaia-Correlation-Id`; je Schreibvorgang eine Audit-Zeile
  `papaia.audit/1` des Aufrufers ohne Werte.
- Die neuen Feldtypen `multiline_text`, `datetime`, `recurrence` und
  `provenance` werden gelesen und geprüft, aber bis zu den eigenen Seiten nur
  als Text gezeigt; Gruppen mit ihnen sind in Mein Bereich nur lesend.

## Folgen

- **Positiv**: Ein neues Modul erscheint ohne Änderung an Mein Bereich, sobald
  Katalog und Registry es nennen. Schema und Vektoren des Kits sind die einzige
  Quelle.
- **Negativ**: Ohne Katalog erscheint kein Modul der Version 2. Ein neues
  Schema erfordert ein neues Kit-Release und dessen Einbindung.

## Verworfene Alternativen

- **Eigene Kopie des Schemas** — zwei Fassungen laufen auseinander (ME-23-A1).
- **Adresse weiter aus der Erklärung** — der Katalog ist die eine Quelle für
  Adresse und Audience (D-08).
