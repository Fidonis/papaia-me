# Mein Bereich: Unterlage für Betriebsrat und Datenschutz

Stand: papaia Me 0.1.0. Diese Datei ist der Beitrag von „Mein Bereich“ zum Datenschutzpaket
der Plattform (Datei `mein-bereich.md` im Paket `docs/de/datenschutz/` des Kerns). Sie
beschreibt in Alltagssprache, was Mein Bereich zeigt, wer was sehen kann, was protokolliert
wird und welche Sperren gelten (ME-39-A1). Jede Aussage nennt in der letzten Spalte das
Abnahmekriterium, das sie belegt. Die Prüfung durch Betriebsrat und Datenschutz hält der
[Prüfbogen](pruefbogen.md) fest.

Die Unterlage liefert Tatsachen. Die rechtliche Prüfung und die Entscheidung über die
Rechtsgrundlagen bleiben Sache des Verantwortlichen. Rechtsquelle: Verordnung (EU) 2016/679
(Datenschutz-Grundverordnung, DSGVO), <https://eur-lex.europa.eu/eli/reg/2016/679/oj>.

Kennungen wie `ME-07-A7` oder `MF-12` verweisen auf Anforderungen der Suite; was sie
bedeuten, steht unter [Requirement references](../requirement-ids.md).

**Kurz gesagt:** Mein Bereich ist die Seite, auf der jede angemeldete Person ihre eigenen
Einstellungen und Daten aus allen Modulen an einer Stelle sieht und ändert. Mein Bereich
speichert diese Werte nicht selbst; jedes Modul hält und prüft seine Daten. Eigene Daten hat
nur der Dienst `prefs` (Vorlieben für Benachrichtigung, Sprache, Erscheinungsbild und
Zeitzone).

## 1 Was Mein Bereich zeigt

Jede Seite zeigt nur Daten der angemeldeten Person. Mein Bereich fragt jedes Modul mit einem
Ausweis (Token), der nur für dieses eine Modul und höchstens 300 Sekunden gilt; das Modul
entnimmt die Person allein dem Ausweis (ME-30-A1).

<!-- abgleich: zeigt -->
| Seite | Inhalt | Kriterium |
|---|---|---|
| Übersicht `/` | je Modul ein Abschnitt mit den Gruppen der Person und einem Satz mit ihren aktuellen Werten | ME-01-A1 |
| Gruppe `/m/{module_name}/{group_id}` | die Einstellungen der Person in einem Modul, z. B. Kanäle, Ruhezeiten, Vertretungen; Ändern und Speichern | ME-02-A1, ME-02-A2 |
| Benachrichtigungen `/notifications` | Vorzugskanal, Ausweichkanal, Frist bis zum Ausweichen, Ruhezeiten mit Wochentagen und Zeitzone der Person aus `prefs`; Ändern und Speichern | ME-07-A1, PLT-84-A1 |
| Module `/groups/{module_id}` | je Modul die Gruppen mit einem Satz zu ihren aktuellen Werten und dem Weg zum Formular | ME-02-A1 |
| Sprache und Erscheinungsbild `/groups/platform` | Sprache, Erscheinungsbild und Zeitzone der Person aus `prefs`; Ändern, auf Standard zurücksetzen und rückgängig machen | ME-02-A1, ME-02-A4, PLT-28-A1 |
| Suche `/search` | Treffer in den Titeln der Gruppen und Einstellungen, die die Person sehen darf | ME-01-A3 |
| Meine Daten `/data` | je Modul und Datenkategorie Anzahl, Zweck, Aufbewahrung und Löschweg; Dienste ohne Übersicht unter „Ohne Einzelanzeige“ mit dem Weg zur Auskunft | ME-09-A1, ME-09-A2, ME-11-A1 |
| Gesamtexport `/data/export` | ZIP-Archiv mit je einer JSON-Datei je Modul, der Inhaltsübersicht `index.json` und `LIESMICH.txt`; nichts davon wird gespeichert | ME-10-A1, ME-10-A2, ME-10-A4 |
| Daten eines Moduls `/data/{module_name}` | je Datenkategorie Anzahl, Zweck, Aufbewahrung, Löschweg und Berichtigung; nach einer Löschung oder einem Antrag die Quittung mit der Kennung des Moduls | ME-11-A1, ME-11-A2, ME-11-A3 |
| Löschen `/data/{module_name}/{category_id}/erase` | Bestätigung mit der Anzahl der Einträge, bevor eine Kategorie gelöscht wird, die die Person selbst löschen kann | ME-11-A2 |
| Antrag `/data/{module_name}/{category_id}/request` | Antrag auf Löschung oder Berichtigung: beim Modul eingetragen, wo es das anbietet, sonst nur angeleitet; vorbereiteter Text mit Modul, Kategorie und Datum und der hinterlegte Datenschutzkontakt; Mein Bereich versendet nichts selbst | ME-11-A3, ME-11-A4 |
| Gedächtnis `/memory` | die Einträge, die sich Assistant über die Person gemerkt hat: Wortlaut als reiner Text, Etikett als Satz, Herkunft und Ablauf; seitenweise und mit Suche im Modul; Ändern und Löschen | ME-03-A1, ME-03-A2, ME-03-A3, ME-03-A4 |
| Eintrag `/memory/{entry_id}` | ein Eintrag oben in der Liste, mit `?edit=1` als Formular zum Berichtigen | ME-04-A1, ME-04-A2 |
| Eintrag löschen `/memory/{entry_id}/delete` | Bestätigung, die den Eintrag mit seinen ersten 120 Zeichen nennt, bevor er gelöscht wird | ME-05-A1 |
| Gedächtnis löschen `/memory/delete-all` | nach frischer Anmeldung die Bestätigung mit der Anzahl der Einträge, die die Person eintippt; danach die Quittung mit Zeit und Kennung des Moduls | ME-05-A2, ME-05-A3 |
| Export des Gedächtnisses `/memory/export` | die Gedächtniseinträge der Person als JSON-Datei, im Gedächtnis der Plattform auch ihre wartenden Vorschläge und Aussagen für Unternehmen und Teams | ME-10-A2 |
| Gedächtnis der Plattform `/memory` | nur wenn der Kern den Dienst `papaia-memory` anbietet: jede Zeile, die ein Modell über die Person bekommen kann, in der Reihenfolge des Modells (ein Modell mit wenig Platz bekommt nur einen Teil), mit Quelle (Unternehmen, Team, die Person selbst) und dem Zeichen „verbindlich“, getrennt für Chat und Arbeitsplatz, dazu, was aus Platzgründen wegfällt; das Gedächtnis von Assistant steht dann unter `/memory/assistant` | ME-03-A1, ME-03-A3, ME-03-A4 |
| Meine Einträge `/memory/mine` | die eigenen Einträge mit Art, Geltung, Herkunft und Tag; Suche, neuer Eintrag, Ändern, Löschen nach Bestätigung | ME-03-A2, ME-04-A1, ME-05-A1 |
| Alle eigenen Einträge löschen `/memory/mine/delete-all` | nach frischer Anmeldung die Bestätigung mit der Anzahl, die die Person eintippt; danach die Quittung des Dienstes | ME-05-A2, ME-05-A3 |
| Vorschläge `/memory/proposals` | was aus den eigenen Nachrichten der Person gelernt wurde und erst nach ihrer Zustimmung zählt: behalten, erst ändern oder ablehnen | ME-04-A1, ME-05-A1 |
| Team und Unternehmen `/memory/shared` | die gemeinsamen Einträge des Unternehmens und der eigenen Teams, die eigenen offenen Vorschläge dafür; keine Namen anderer Personen | ME-03-A4, ME-35-A3 |
| Pflege eines Teams `/memory/teams/{team}` | nur für benannte Pflegende eines Teams: dessen Einträge, Verlauf und offene Vorschläge; wer etwas vorgeschlagen oder geschrieben hat, erscheint nur als „Sie“ oder „eine andere Person“; kein Weg zu persönlichen Einträgen | ME-32-A1, ME-35-A3 |
| Einstellungen des Gedächtnisses `/memory/settings` | ob, wo und wie das eigene Gedächtnis zählt und lernt; wo der Dienst Aussagen über Unternehmen und Teams sammelt, die Einwilligung der Person dazu und die Liste dessen, was von ihr wartet, mit Zurücknehmen; Wege zu Export und Löschung | ME-02-A1 |
| Meine Dokumente `/documents` | die eigenen Dokumente der Person in ihrer persönlichen Sammlung beim Suchserver: Titel, Dateiname, Größe und Tag des Hinzufügens, die Datenklasse der Sammlung und wer die Dokumente sehen kann; Datei hinzufügen (TXT oder Markdown; PDF, DOCX und ODT, wenn der Suchserver Dateien annimmt), Hinzufügen rückgängig machen; die Seite gibt es nur, wenn der Katalog die persönlichen Vorgänge des Suchservers ausweist | ME-32-A1, ME-30-A1 |
| Suche in den Dokumenten `/documents/search` | die Suchanfrage der Person und die Stellen ihrer eigenen Dokumente, die ihr am nächsten kommen, mit dem Titel des Dokuments; Mein Bereich speichert und protokolliert weder Anfrage noch Stellen; es gibt sie nur, wenn der Katalog den Vorgang `search_personal_documents` ausweist | ME-30-A1 |
| Dokument löschen `/documents/delete` | Bestätigung, die das Dokument mit seinem Titel nennt, bevor es gelöscht wird | ME-32-A2 |
| Export der Dokumente `/documents/export` | die eigenen Dokumente mit ihrem vollen Text als JSON-Datei; nichts davon wird gespeichert | ME-10-A2, ME-33-A1 |
| Aktivität `/activity` | die eigenen Schreibvorgänge der Person aus den Modulen (Zeitpunkt, Modul, Art, Kennung; keine Werte), ihre eigenen ändernden, sendenden und löschenden Vorgänge aus dem zentralen Audit (Zeitpunkt, Katalogeintrag, Funktion, Wirkung, Ergebnis, Kennung, gegebenenfalls Objektart und Datenklasse; keine Werte, keine Objektkennungen) und jede Abfrage im Audit-Log mit Personenfilter über sie (Zeitpunkt, Rolle, abgefragter Zeitraum; nie der Name der prüfenden Person) | ME-35-A2, PLT-64-A2 |
<!-- ende abgleich -->

Ein Modul, das nicht antwortet, erscheint als „derzeit nicht erreichbar“; die Auskunft gilt
dann ausdrücklich als unvollständig (ME-09-A3).

## 2 Wer was sehen kann

<!-- abgleich: sicht -->
| Wer | Was | Kriterium |
|---|---|---|
| die angemeldete Person | nur die eigenen Werte, Datensätze und Exporte; eine fremde Kennung ergibt „nicht gefunden“ | ME-32-A1, ME-32-A2, ME-32-A3 |
| Verwaltung (Rolle Administration) | in Mein Bereich nur die eigenen Daten; es gibt kein Bedienelement und keine Adresse, um eine andere Person zu wählen | ME-34-A1 |
| Suchserver (Katalogeintrag mit den persönlichen Vorgängen) | die Dokumente, die die Person auf der Seite „Meine Dokumente“ hinzufügt, in ihrer persönlichen Sammlung; er leitet die Sammlung allein aus dem Ausweis der Person ab, Mein Bereich nennt weder Person noch Sammlung | ME-30-A1, ME-32-A2 |
| andere Module und Dienste | keine Daten aus Mein Bereich; jeder Ausweis gilt für genau ein Modul, ein für ein Modul getauschter Ausweis wird von einem anderen abgelehnt | ME-30-A1, ME-30-A3 |
| Dienste für Benachrichtigungen | aus `prefs` nur die Benachrichtigungsfelder und die Zeitzone einer Person, lesend, mit eigener Rolle (siehe [Verarbeitung](#5-verarbeitung)) | PLT-84-A1, PLT-84-A3 |
| Rolle Audit-Prüfung | die Zeilen im Audit-Log nach [Abschnitt 3](#3-was-protokolliert-wird) im zentralen Audit, nach den Regeln des Kerns | PLT-64-A1, PLT-64-A2 |
| Personen mit Zugriff auf Host, Datenbank oder Sicherung | technisch die Rohdaten von `prefs` und die Zeilen im Audit-Log (Restwege, siehe [Mitbestimmung](#7-mitbestimmung)) | ME-34-A4, ME-36-A1 |
<!-- ende abgleich -->

Mein Bereich zeigt Seiten mit Personendaten mit dem Kopf `Cache-Control: no-store`; nach dem
Abmelden zeigt „Zurück“ im Browser keine Inhalte der vorigen Person (ME-32-A4, ME-36-A3).

## 3 Was protokolliert wird

Mein Bereich und `prefs` schreiben je Vorgang eine Zeile im Format `papaia.audit/1` an das
zentrale Audit der Plattform. Eine Zeile enthält Zeitpunkt, Vorgangskennung, schreibenden
Dienst, Ergebnis (erlaubt, abgelehnt, Fehler), die Kennung der Person (`sub`), die Art der
Kennung, den anfragenden Dienst, den Vorgang und gegebenenfalls einen Fehlercode oder eine
Anzahl. Sie enthält **keine** Inhalte: keine Werte, keine Texte, keine Suchbegriffe, keine
Ausweise (ME-35-A1, PLT-19-A4). Bei `prefs` stehen nur die Namen der geänderten Felder in der
Zeile, nie ihre Werte (PLT-84-A1).

Lesen ohne Ablehnung wird nicht protokolliert; protokolliert werden Abmeldungen, Exporte,
jeder Schreibvorgang und jede Ablehnung.

<!-- abgleich: protokoll -->
| Vorgang | Wann eine Zeile entsteht | Kriterium |
|---|---|---|
| `logout` | die Person meldet sich ab | ME-35-A2 |
| `backchannel_logout` | der Anmeldedienst beendet die Sitzung, oder Mein Bereich lehnt diesen Aufruf ab | ME-35-A2 |
| `request` | ein schreibender Aufruf von einer fremden Seite wird abgelehnt (Fehlercode `foreign_origin`) | ME-35-A2 |
| `login_failed` | eine Anmeldung in eine Sitzung, die jemand anderes übernommen hat, wird abgelehnt (Fehlercode `impersonated_session`; die handelnde Kennung als `sub`, die Person als Objekt) | ME-34-A2 |
| `exchange_rejected` | der Tausch des Ausweises für ein Modul wird abgelehnt, oder der erhaltene Ausweis besteht die Prüfung nicht | ME-30-A2 |
| `platform_settings` | die Person speichert Sprache, Erscheinungsbild oder Zeitzone, setzt sie zurück oder macht das rückgängig (erlaubt, abgelehnt oder Fehler; ohne Werte) | ME-02-A1, PLT-28-A1 |
| `language` | die Person wählt die Sprache im Kontomenü (ohne Wert) | PLT-28-A1 |
| `appearance` | die Person schaltet hell oder dunkel in der Fußzeile (ohne Wert) | PLT-28-A2 |
| `sidebar` | die Person klappt die Seitenleiste ein oder aus (ohne Wert) | ME-35-A2 |
| `data_export` | Gesamtexport ausgeführt, oder frische Anmeldung verlangt | ME-33-A1 |
| `memory_export` | Export des Gedächtnisses ausgeführt, oder frische Anmeldung verlangt | ME-33-A1 |
| `documents_export` | Export der eigenen Dokumente ausgeführt, oder frische Anmeldung verlangt | ME-33-A1 |
| `add_personal_document` | die Person fügt auf der Seite „Meine Dokumente“ ein Dokument hinzu (erlaubt, abgelehnt oder Fehler; Ziel: Katalogeintrag des Suchservers; ohne Titel, Dateiname und Text) | ME-35-A1 |
| `delete_personal_document` | die Person löscht ein eigenes Dokument oder macht das Hinzufügen rückgängig (erlaubt, abgelehnt oder Fehler; ohne Titel und Text) | ME-35-A1 |
| `me.write` | Mein Bereich speichert für die Person in `prefs` (Seite „Benachrichtigungen“): erlaubt, abgelehnt oder Fehler, mit der Vorgangskennung des Aufrufs, ohne Werte | PLT-84-A1 |
| `end_mandate` | die Person beendet die Vollmacht eines Moduls für eines ihrer Zugangskonten im Verbindungsregister (Objekt: Vollmacht mit der Kennung des Kontos; ohne Bezeichnung des Kontos, ohne Zugangsdaten); nur bei Erfolg | ME-13-A2 |
| `data_erase` | die Löschung einer Kategorie verlangt eine frische Anmeldung, bevor etwas gesendet wird | ME-11-A2 |
| `memory_delete_all` | das Löschen des ganzen Gedächtnisses verlangt eine frische Anmeldung, bevor etwas gesendet wird | ME-05-A2 |
| `write_own` | die Person ändert ihre Vorlieben in `prefs` (erlaubt oder abgelehnt; mit den Feldnamen) | PLT-84-A1 |
| `write_other` | jemand versucht, die Vorlieben einer anderen Person zu schreiben; immer abgelehnt | PLT-84-A4 |
| `read_own` | das Lesen der eigenen Vorlieben wird abgelehnt (z. B. ungültiger Ausweis) | PLT-84-A3 |
| `read_notifications` | ein Dienst für Benachrichtigungen liest Felder einer Person und wird abgelehnt | PLT-84-A3 |
| `read_channels` | das Lesen der Kanalzustände (welche Kanäle die Verwaltung abgeschaltet hat) wird abgelehnt, z. B. für ein Dienstkonto ohne Leserecht oder bei unzulässigen Angaben | ME-07-A7 |
| `channel.test` | die Person fordert auf der Seite „Benachrichtigungen“ eine Testnachricht an (Zeile von Mein Bereich und, für Mail, von `prefs`): Kanal und Ergebnis (gesendet, abgelehnt, Grenze erreicht, nicht verfügbar, fehlgeschlagen), nie Adresse, Betreff oder Text | ME-07-A8 |
| `channel_test` | die Anfrage einer Testnachricht per Mail wird von der Prüfkette von `prefs` abgelehnt (z. B. ein Dienstkonto) | ME-07-A8 |
<!-- ende abgleich -->

Jede Berichtigung oder Löschung eines Gedächtniseintrags ergibt eine Zeile mit dem Vorgang
`me.update`, `me.delete` oder `me.delete_all` und der Kennung des Aufrufs, die auch das Modul
erhält; der Wortlaut des Eintrags steht nie darin (ME-04-A3, ME-05-A1, ME-35-A1).

Im Gedächtnis der Plattform kommen `me.create`, `me.confirm` (die Person stimmt einem Vorschlag
zu), `me.confirm_delete` (sie stimmt einem Vorschlag zu, der einen Eintrag mit seinen früheren
Fassungen löscht) und `me.write` (ihre Einstellungen) dazu, für gemeinsame Einträge `me.suggest`,
`me.suggest_withdraw`, `me.shared_create`, `me.shared_update`, `me.shared_withdraw`,
`me.shared_accept` und `me.shared_reject`. Auch hier steht nie ein Wortlaut, ein Suchwort oder
die Kennung eines Eintrags in der Zeile (ME-35-A1).

Jede Löschung und jeder Antrag in einem Modul ergibt wie jeder andere Schreibvorgang eine Zeile
mit dem Vorgang `me.erase`, `me.erasure_request` oder `me.rectification_request`, der Kennung des
Aufrufs, die auch das Modul erhält, und bei einer Löschung der Anzahl gelöschter Einträge; die
Kategorie, ihr Inhalt und die Anmerkung der Person stehen nicht darin (ME-11-A2, ME-35-A1).

Wer diese Zeilen lesen darf und wie lange sie aufbewahrt werden, regelt das zentrale Audit
des Kerns (Datei `protokollierung.md` im Datenschutzpaket): nur die Rolle Audit-Prüfung, Namen
nur mit Begründung und zweiter Person (PLT-64-A1, PLT-64-A2).

Auf der Seite „Aktivität“ sieht die Person, wann jemand mit Personenfilter ins Audit-Log
gesehen hat (governance GV-31): Zeitpunkt, die Rolle Audit-Prüfung und den abgefragten
Zeitraum, nie den Namen der prüfenden Person. Mein Bereich fragt dafür beim Öffnen der Seite
das zentrale Audit (`GET /v1/me/reads`) mit einem Ausweis nur für das Audit und mit seinem
eigenen Client-Zertifikat; es führt keine eigene Liste und speichert nichts davon. Das
zentrale Audit antwortet nur mit den Abfragen über die angemeldete Person (PLT-64-A2).

Auf demselben Weg fragt Mein Bereich beim Öffnen der Seite die eigenen Vorgänge der Person
ab (`GET /v1/me/operations`): was sie über ein Modul geändert, gesendet oder gelöscht hat,
auch über den Chat, Assistant oder ein Add-on, ohne Werte und ohne Kennungen von Objekten.
Lesende Zugriffe gehören nicht dazu. Das zentrale Audit antwortet nur mit den Vorgängen der
angemeldeten Person; Mein Bereich zeigt sie an und speichert nichts davon.

## 4 Was technisch gesperrt ist

<!-- abgleich: gesperrt -->
| Sperre | Wie | Kriterium |
|---|---|---|
| Daten anderer Personen | jede Adresse und jeder Export gilt nur für die angemeldete Person; eine Person über Parameter oder Kopfzeilen zu wählen ist nicht möglich | ME-32-A2, ME-32-A3, ME-34-A1 |
| Auswertung „Nutzung je Person“ | Mein Bereich und `prefs` haben keinen Endpunkt für Kennzahlen (`/metrics`) und keinen Abruf von Nutzung, Statistik oder Berichten; eine Auswertung nach Person wird in Oberflächen und Schnittstellen von Mein Bereich und `prefs` nicht angeboten und ist dort gesperrt; mit Zugriff auf Host oder Datenbanken bleiben Rohdaten lesbar (siehe [Mitbestimmung](#7-mitbestimmung)) | ME-35-A3 |
| Inhalte im Audit-Log | jede Zeile im Audit-Log wird vor dem Schreiben gegen das Schema `papaia.audit/1` geprüft; Werte und Texte haben darin keinen Platz | ME-35-A1, PLT-19-A4 |
| Eigene Speicherung | der Dienst `me-web` läuft mit schreibgeschütztem Dateisystem und ohne eigenes Volume | ME-36-A1, ME-36-A2 |
| Schreiben für andere | `prefs` kennt zum Schreiben nur `/api/v1/preferences/me`; ein Schreibversuch für eine andere Person wird technisch gesperrt und protokolliert | PLT-84-A4 |
| Sprache und Erscheinungsbild | Dienste für Benachrichtigungen können `locale`, `appearance` und `welcome_seen` nicht lesen; technisch gesperrt | PLT-84-A3 |
| Löschen ohne frische Anmeldung | das Löschen einer Kategorie über `/data/{module_name}/{category_id}/erase` verlangt eine Anmeldung, die höchstens 300 Sekunden alt ist, und die Bestätigung mit der Anzahl der Einträge; das Modul prüft selbst noch einmal; Gedächtnis und Erinnerungen werden nur auf ihren eigenen Seiten gelöscht | ME-11-A2, ME-33-A2 |
| Gedächtnis ohne frische Anmeldung löschen | das Löschen aller Einträge über `/memory/delete-all` und über `/memory/mine/delete-all` verlangt eine Anmeldung, die höchstens 300 Sekunden alt ist, und die eingetippte Anzahl der Einträge; das Modul prüft selbst noch einmal; ein einzelner Eintrag wird nach Bestätigung ohne frische Anmeldung gelöscht | ME-05-A2, ME-33-A2 |
| Exporte ohne frische Anmeldung | Gesamtexport `/data/export`, Export des Gedächtnisses `/memory/export` und Export der Dokumente `/documents/export` verlangen eine Anmeldung, die höchstens 300 Sekunden alt ist, und eine Bestätigung; das Modul prüft selbst noch einmal | ME-33-A1, ME-33-A2, ME-33-A3 |
| Dokumente anderer Personen | Mein Bereich ruft beim Suchserver nur die Vorgänge für die eigene Sammlung auf, mit dem Ausweis der Person und ohne Angabe einer Person oder Sammlung; die Vorgänge für Auskunft und Löschung über eine andere Person ruft Mein Bereich nie auf; die Kennung eines fremden Dokuments ergibt „nicht gefunden“ | ME-30-A1, ME-32-A2 |
| Ausweis für mehrere Module | ein Tausch mit zwei Zielgruppen wird abgelehnt; ein Ausweis gilt für genau ein Modul | ME-30-A2, ME-30-A3 |
| Fremde Seiten | schreibende Aufrufe von einer anderen Seite werden abgelehnt | ME-35-A2 |
<!-- ende abgleich -->

## 5 Verarbeitung

Entwurf für den Eintrag im Verzeichnis der Verarbeitungstätigkeiten (Art. 30 DSGVO). Die
Tabellen je Datenkategorie erzeugt der Kern aus den Angaben der Module (Datei
`vvt/mein-bereich.md` im Datenschutzpaket).

- **Zweck von `me-web`:** Bedienung. Mein Bereich zeigt und ändert Werte, die die Module
  halten, und reicht sie an das jeweilige Modul weiter. **Keine eigene Speicherung**; Sitzungen
  liegen nur im Arbeitsspeicher und enden mit Abmeldung oder Neustart (ME-36-A1, ME-37-A3).
- **Zweck von `prefs`:** Vorlieben der Person für Benachrichtigung, Sprache, Erscheinungsbild,
  Zeitzone und gesehene Begrüßungshinweise; Benachrichtigungen der Module richten sich danach
  (PLT-84-A1, PLT-84-A5).
- **Betroffene Personen:** angemeldete Beschäftigte und andere Nutzende der Plattform.
- **Rechtsgrundlage:** Vorschlag Art. 6 Abs. 1 lit. b DSGVO (Bereitstellung des
  Arbeitsmittels); vom Verantwortlichen zu prüfen und festzulegen.
- **Testnachricht (ME-07-A8):** Fordert die Person eine Testnachricht per Mail an, sendet
  `prefs` eine reine Textmail an die bestätigte Adresse aus ihrem eigenen Ausweis über den
  Mail-Ausgang der Plattform; die Adresse wird nicht gespeichert. Die Testnachricht im
  Chatfenster legt Assistant an; Mein Bereich sendet selbst nichts.
- **Eigene Dokumente (Seite „Meine Dokumente“):** Mein Bereich liest die hochgeladene
  Datei nur im Arbeitsspeicher und reicht sie an den Suchserver weiter, der im Katalog die
  persönlichen Vorgänge ausweist: eine Textdatei als Text, eine PDF-, DOCX- oder ODT-Datei
  unverändert, wenn der Suchserver laut Katalog Dateien annimmt. Den Text einer solchen Datei
  liest der Suchserver selbst aus, über den Textauslesedienst der Plattform; die Datei wird
  dabei nur im Arbeitsspeicher verarbeitet und nicht gespeichert, weder in Mein Bereich noch
  beim Suchserver. Der Suchserver zerlegt den Text, lässt ihn über
  den Modellzugang der Plattform in Suchvektoren umrechnen (Einbettung, mit der Datenklasse
  der Sammlung) und speichert Text, Titel, Dateiname, Größe und Zeitpunkt in der persönlichen
  Sammlung der Person, bis die Person das Dokument löscht. Zweck: Suche in den eigenen
  Dokumenten für die Person selbst, auf derselben Seite oder in einem Chat, dessen Modelle für
  die Datenklasse freigegeben sind. Eine Suchanfrage auf der Seite geht an den Suchserver, der
  sie über den Modellzugang der Plattform ebenso einbettet. Mein Bereich speichert nichts davon.
- **Frist:** Vorlieben in `prefs` bis zur Löschung des Kontos. Einträge zu angeforderten
  Testnachrichten höchstens 10 Minuten. Zeilen im Audit-Log nach der Frist
  des zentralen Audits (siehe [Abschnitt 3](#3-was-protokolliert-wird)).
- **Empfänger:** intern die Module der Plattform, für eigene Dokumente der Suchserver, sein
  Textauslesedienst und der Modellzugang der Plattform; extern niemand, solange der Betreiber
  den Modellzugang für die Datenklasse der Sammlung nicht an einen externen Anbieter leitet.
- **Felder im Audit-Log von `me-web`:** Zeitpunkt, Vorgangskennung, schreibender Dienst,
  laufende Nummer, Art der Zeile, Ergebnis, auslösende Seite, Kennung der Person (`sub`), Art
  der Kennung, Client von Mein Bereich, Ziel (Katalogeintrag), Vorgang, Wirkung und, wo es
  zutrifft, Fehlercode, Anzahl, betroffene Person oder Modul des Token-Tauschs; nie Werte,
  Texte oder Tokens. Die Feldnamen und die empfohlene Frist stehen in der
  [Betriebsdoku](../betrieb-installation-upgrade-sicherung.md#zugriffsprotokoll-audit-log-von-me-web)
  (ME-35-A4, ME-37-A3).

Speicherort:

<!-- abgleich: speicher -->
| Ort | Inhalt | Kriterium |
|---|---|---|
| Volume `prefs-db` | Datenbank des Dienstes prefs: je Person ein Datensatz mit den Feldern unten, die noch nicht zugestellten Zeilen für das Audit-Log und je angeforderter Testnachricht Kennung der Person, Kanal und Zeitpunkt, höchstens 10 Minuten lang (Grenze von 3 je 10 Minuten) | PLT-84-A2, ME-07-A8 |
<!-- ende abgleich -->

Felder von `prefs` und wer sie außer der Person lesen darf:

<!-- abgleich: prefs -->
| Feld | Lesbar für Dienste für Benachrichtigungen | Inhalt |
|---|---|---|
| `preferred_channel` | ja | bevorzugter Kanal (Mail oder Chatfenster) |
| `fallback_channel` | ja | Ausweichkanal oder keiner |
| `fallback_after` | ja | Wartezeit in Minuten bis zum Ausweichen |
| `quiet_hours` | ja | Ruhezeiten mit Tagen und Uhrzeiten |
| `time_zone` | ja | Zeitzone |
| `locale` | nein | Sprache der Oberfläche |
| `appearance` | nein | hell, dunkel oder wie das System |
| `welcome_seen` | nein | Zeitpunkt, zu dem ein Begrüßungshinweis gesehen wurde, je Oberfläche |
<!-- ende abgleich -->

<!-- abgleich: leser -->
Lesen dürfen außer der Person nur die Dienstkonten `svc-assist-notify`, `svc-flow-notify`
und `svc-studio-notify` mit der Rolle `prefs-read`; sie halten die Werte höchstens 300
Sekunden (PLT-84-A2, PLT-84-A3).
<!-- ende abgleich -->

## 6 Betroffenenrechte

Wie die Person ihre Rechte nach Art. 15 bis 21 DSGVO wahrnimmt. Die Zuordnung je Modul und
Datenkategorie zeigt Mein Bereich auf der Seite „Meine Daten“ (ME-11-A1, ME-37-A1).

<!-- abgleich: rechte -->
| Recht | Weg in Mein Bereich oder Antragsweg | Kriterium |
|---|---|---|
| Art. 15 Auskunft | Seite „Meine Daten“; Gesamtexport; eigene Dokumente auf der Seite „Meine Dokumente“ und in ihrem Export | ME-09-A1, ME-10-A1 |
| Art. 16 Berichtigung | Einstellungen auf der Seite der Gruppe ändern; Vorlieben über `prefs`; sonst je Kategorie „Berichtigung beantragen“ in „Meine Daten“ | ME-02-A1, PLT-84-A1, ME-11-A3 |
| Art. 17 Löschung | eigene Dokumente einzeln auf der Seite „Meine Dokumente“; je Kategorie selbst löschen, wo das Modul es anbietet (frische Anmeldung, Quittung des Moduls); sonst Antrag, beim Modul eingetragen oder angeleitet, mit vorbereitetem Text an den hinterlegten Kontakt; Vorlieben werden mit dem Konto gelöscht | ME-11-A2, ME-11-A3 |
| Art. 18 Einschränkung der Verarbeitung | Antrag beim Verantwortlichen über den in „Meine Daten“ hinterlegten Kontakt | ME-11-A3 |
| Art. 19 Mitteilung an Empfänger | Pflicht des Verantwortlichen; Empfänger sind nur die Module der Plattform (siehe [Verarbeitung](#5-verarbeitung)) | ME-37-A1 |
| Art. 20 Datenübertragbarkeit | Gesamtexport als ZIP mit JSON-Dateien und Formatbeschreibung je Modul; eigene Dokumente als JSON-Datei über „Meine Dokumente“ | ME-10-A1, ME-10-A5 |
| Art. 21 Widerspruch | Antrag beim Verantwortlichen über den in „Meine Daten“ hinterlegten Kontakt | ME-11-A3 |
<!-- ende abgleich -->

Je Modul und Datenkategorie (ME-37-A1). „in Me“ nennt die Stelle in Mein Bereich, „Antrag“
den Weg über den Datenschutzkontakt der Installation, den „Meine Daten“ und `LIESMICH.txt`
im Export nennen. Welche Kategorien ein Modul tatsächlich führt, steht in seiner Zusammenfassung
auf der Seite „Meine Daten“; die Seite des Moduls dort (`/data/{module_name}`) zeigt den
Löschweg jeder Kategorie mit der Schaltfläche „Löschen“ oder „Löschung beantragen“ und für
jede Kategorie „Berichtigung beantragen“. Die Angabe „Weg laut Spalte ‚Löschen‘“ in der Tabelle
heißt: der Weg, den das Modul für die Kategorie erklärt.

<!-- abgleich: rechte-module -->
| Modul | Datenkategorie | Auskunft | Berichtigung | Löschung | Übertragbarkeit |
|---|---|---|---|---|---|
| Assistant | Gedächtnis | in Me: „Meine Daten“, Gesamtexport, Export des Gedächtnisses | in Me: Seite „Gedächtnis“ | in Me: Seite „Gedächtnis“, einzeln oder alle | in Me: Gesamtexport, Export des Gedächtnisses |
| Gedächtnis | Gedächtnis | in Me: Seite „Gedächtnis“, „Meine Daten“, Gesamtexport, Export des Gedächtnisses | in Me: Seite „Gedächtnis“ | in Me: Seite „Gedächtnis“, einzeln oder alle; „Meine Daten“, die ganze Kategorie | in Me: Gesamtexport, Export des Gedächtnisses |
| Assistant | Erinnerungen | in Me: „Meine Daten“, Gesamtexport | in Me: Seite „Erinnerungen“ | in Me: Seite „Erinnerungen“ | in Me: Gesamtexport |
| Assistant | Einstellungen | in Me: „Meine Daten“, Gesamtexport | in Me: Einstellungsseite des Moduls | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Assistant | Aufzeichnung der Aktionen | in Me: „Meine Daten“, Gesamtexport | Antrag: Datenschutzkontakt | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Flow | Einstellungen der Benachrichtigungen | in Me: „Meine Daten“, Gesamtexport | in Me: Seite „Benachrichtigungen“ | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Flow | Vertretungen und Übergaben | in Me: „Meine Daten“, Gesamtexport | in Me: Seite „Vertretungen“ | in Me: Seite „Vertretungen“, Eintrag beenden | in Me: Gesamtexport |
| Flow | Gestartete Abläufe, Freigaben, Zugriffsnachweise | in Me: „Meine Daten“, Gesamtexport | Antrag: Datenschutzkontakt | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Studio | jede Kategorie der Zusammenfassung | in Me: „Meine Daten“, Gesamtexport | in Me: Einstellungsseite, wo das Feld änderbar ist; sonst Antrag: Datenschutzkontakt | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Suchserver | Eigene Dokumente | in Me: Seite „Meine Dokumente“, Export der Dokumente | in Me: Seite „Meine Dokumente“, Dokument löschen und neu hinzufügen | in Me: Seite „Meine Dokumente“, je Dokument | in Me: Export der Dokumente |
| Data | Vorhaben und Fragetexte | in Me: „Meine Daten“, Gesamtexport | Antrag: Datenschutzkontakt | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“; verwendete Definitionen bleiben | in Me: Gesamtexport |
| Verbindungsregister | Anbindungen und Zugangskonten | in Me: „Meine Daten“, Seite „Meine Anbindungen“, Gesamtexport | Antrag: Datenschutzkontakt | Antrag: Weg laut Spalte „Löschen“ in „Meine Daten“ | in Me: Gesamtexport |
| Chat | Gespräche und hochgeladene Dateien | Antrag: Datenschutzkontakt (Abschnitt „Ohne Einzelanzeige“) | Antrag: Datenschutzkontakt | Antrag: Datenschutzkontakt; Löschung mit dem Konto | Antrag: Datenschutzkontakt |
| Modellzugang | Nutzungsdaten je Anfrage | Antrag: Datenschutzkontakt (Abschnitt „Ohne Einzelanzeige“) | Antrag: Datenschutzkontakt | Antrag: Datenschutzkontakt; Löschung mit dem Konto | Antrag: Datenschutzkontakt |
| Anmeldedienst | Identität und Sitzungen | Antrag: Datenschutzkontakt; Einsicht in der Kontoverwaltung | Antrag: Kontoverwaltung der Anmeldung | Antrag: Datenschutzkontakt; Löschung mit dem Konto | Antrag: Datenschutzkontakt |
| Mein Bereich (`prefs`) | Vorlieben | in Me: Seite „Benachrichtigungen“, Sprache und Erscheinungsbild im Kontomenü | in Me: dieselben Stellen | Antrag: Löschung mit dem Konto | Antrag: Datenschutzkontakt |
<!-- ende abgleich -->

## 7 Mitbestimmung

Mein Bereich bietet keine Auswertung über einzelne Personen an und sperrt sie in
Oberflächen und Schnittstellen; mit Zugriff auf Host oder Datenbanken bleiben Rohdaten
technisch lesbar (Restwege nach governance GV-27).

- Die protokollierten Vorgänge stehen vollständig in [Abschnitt 3](#3-was-protokolliert-wird),
  ohne Inhalte (ME-35-A1, ME-35-A3).
- Restwege: Personen mit Zugriff auf den Host, auf die Datenbank `prefs-db` oder auf die
  Sicherung können Vorlieben und noch nicht zugestellte Zeilen für das Audit-Log lesen; die Verwaltung
  des Anmeldedienstes kann Kennwörter zurücksetzen. Organisatorische Maßnahmen dafür
  (Zahl der Personen, Audit-Log der Zugriffe, Regel in der Betriebsvereinbarung) legt der
  Betreiber fest (ME-34-A4).
- Restwege bei eigenen Dokumenten: Personen mit dem Dienstschlüssel der Vektordatenbank des
  Suchservers, mit Zugriff auf ihre Sicherungen oder auf die Aufzeichnungen des Modellzugangs
  können die Texte lesen; über die Werkzeuge der Plattform kann sie niemand außer der Person
  öffnen, auch die Verwaltung nicht (ME-32-A1).
- Ob die Plattform zur Überwachung geeignet ist im Sinne des § 87 Abs. 1 Nr. 6 BetrVG,
  beurteilen Arbeitgeber und Betriebsrat
  (<https://www.gesetze-im-internet.de/betrvg/__87.html>); diese Unterlage liefert dafür die
  Tatsachen zu Mein Bereich.
