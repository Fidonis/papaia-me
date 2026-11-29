# Requirement references

Some documents of this repository, mainly the traceability table and the
documents for the works council and the data protection officer, name the
requirement a statement or a test belongs to, for example `ME-07-A7` or
`MF-12`. These references point into the requirement list and the
specification of the papaia suite, which the suite's maintainers keep. The
list itself is not part of this repository; the documents state in their own
words what each referenced requirement asks for, so they can be read without
it. A reference is a stable name: when a requirement changes, its name stays.

| Form | Meaning |
| --- | --- |
| `ME-nn` | A requirement of papaia Me (Mein Bereich), for example `ME-07`: notification preferences. |
| `ME-nn-An` | Acceptance criterion `n` of that requirement, for example `ME-07-A7`: a channel switched off by the operator cannot be chosen. [`traceability.md`](traceability.md) lists every MUSS criterion of Me with the tests that prove it. |
| `MF-nn` | An item of the module specification of Me: how the area fulfils one or more `ME` requirements (pages, routes, settings). |
| `PLT-nn` (`PLT-nn-An`) | A requirement of the platform as a whole that Me shares with every module, for example sign-in, audit format or accessibility. |
| `ASS-nn` | A requirement of the assistant module that Me takes part in, for example reminders shown in the area. |
| `GV-nn` | A governance requirement of the platform: what is logged, who may read the logs, and what the works council and the data protection officer are told. |
| `UXA-Pnn` | A finding of the user experience review of the suite that the area follows, for example the welcome steps of the overview. |

"MUSS" (must), "SOLL" (should) and "KANN" (may) are the binding levels of a
requirement in the German original of the list.

## Auf Deutsch

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf die Anforderungsliste und
das Pflichtenheft der papaia-Suite. Die Liste liegt nicht in diesem Repository;
die Unterlagen sagen an der jeweiligen Stelle selbst, was gefordert ist. `ME`
sind Anforderungen an Mein Bereich (`-An` ihr Abnahmekriterium), `MF`
Festlegungen des Modul-Pflichtenhefts, `PLT` Anforderungen an die ganze
Plattform, `ASS` an den Assistant, `GV` an Protokollierung und Mitbestimmung,
`UXA-P` Befunde der Prüfung der Bedienbarkeit.
