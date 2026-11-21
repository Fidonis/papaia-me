# Trennung je Person und kein Einblick der Verwaltung (Betrieb)

Diese Seite richtet sich an den Betrieb. Sie beschreibt, was Mein Bereich (`me-web`)
selbst gegen den Einblick in persönliche Inhalte tut, und welche Wege außerhalb von
Mein Bereich bestehen bleiben, mit den dafür vorgesehenen organisatorischen Maßnahmen.

## Was Mein Bereich selbst sicherstellt

- **Keine Inhalte in Mein Bereich.** `me-web` hält Werte, Einträge und Gedächtnis
  nur für die Dauer einer Anfrage und in der Sitzung im Arbeitsspeicher. Der Container
  läuft mit schreibgeschütztem Dateisystem, ohne Volume, ohne Zusatzfähigkeiten und
  mit einem `/tmp` von 16 MiB im Arbeitsspeicher (`noexec`). Nach einem Neustart sind
  alle Personen abgemeldet; Werte und Inhalte stammen unverändert aus den Modulen.
  Mein Bereich hat nichts zu sichern.
- **Audit-Log ohne Inhalte.** Jede Zeile im Audit-Log (`papaia.audit/1`) nennt Person
  (`sub`), Vorgang, Ergebnis und Korrelationskennung, nie Werte, Texte oder Suchbegriffe.
- **Nur die eigene Person.** Jede Anfrage an ein Modul trägt das getauschte Token der
  angemeldeten Person; das Modul nimmt die Person aus `sub`. Es gibt keine Adresse und
  kein Bedienelement, um eine andere Person zu wählen, und keine Verwaltungsansicht.
  Rollen im Realm (auch `admin`, `realm-admin`) ändern daran nichts. Parameter oder
  Kopfzeilen, die eine andere Person nennen, bleiben ohne Wirkung. Die Kennung eines
  Eintrags einer anderen Person ergibt „Nicht gefunden“, wie eine unbekannte Kennung.
- **Keine übernommene Sitzung.** Trägt ein Token eine handelnde Identität neben der
  Person (`impersonator.id` aus den Keycloak-Mappern oder `act.sub` nach RFC 8693),
  verweigert Mein Bereich die Anmeldung mit einer Meldung. Das Audit-Log enthält eine
  Zeile `login_failed` mit `error_code` `impersonated_session`, der handelnden
  Identität als `sub` und der betroffenen Person als `object_ref`. Ergibt eine
  Erneuerung der Tokens eine solche Sitzung, endet sie.
- **Kein Zwischenspeichern.** Alle Seiten tragen `Cache-Control: no-store`,
  `Pragma: no-cache` und `Expires: 0`. Abmelden sendet `Clear-Site-Data`
  (`"cache", "cookies", "storage"`), eine neue Anmeldung im selben Browser
  `Clear-Site-Data` (`"cache", "storage"`). „Zurück“ im Browser zeigt danach keine
  Inhalte der vorigen Person.

## Verbleibende Wege und organisatorische Maßnahmen

Die Maßnahmen sind Vorgaben an den Betrieb jeder Installation; der Betreiber bestätigt
sie bei der Abnahme und hält Abweichungen schriftlich fest.

| Weg | Was möglich bleibt | Technische Vorkehrung | Organisatorische Maßnahme |
| --- | --- | --- | --- |
| Sitzungsübernahme im Anmeldedienst | Die Verwaltung könnte im Anmeldedienst als eine Person handeln | Funktion im Realm abgeschaltet (`--features-disabled=impersonation`); Mein Bereich verweigert zusätzlich jede übernommene Sitzung und protokolliert den Versuch | Die Abschaltung ist Teil der Abnahme jeder Installation; eine Wiedereinschaltung ist eine Änderung mit Freigabe durch die Geschäftsführung und die Datenschutzbeauftragte und wird angekündigt |
| Zurücksetzen des Kennworts durch die Verwaltung | Wer das Kennwort zurücksetzt, kann sich danach als die Person anmelden | Keycloak setzt die Pflichtaktion `UPDATE_PASSWORD`; das Admin-Ereignis steht im Audit (`password_reset_by_admin`), die Person erhält eine Mail und einen Eintrag unter „Aktivität“ | Zurücksetzen nur auf Anfrage der Person selbst und nach Prüfung ihrer Identität (Vier-Augen-Prinzip); jede Rücksetzung wird mit Anlass dokumentiert; die Liste der Rücksetzungen wird monatlich durch die Datenschutzbeauftragte gesichtet |
| Zugriff auf die Datenbanken der Module | Wer Zugang zur Datenbank eines Moduls hat, kann dessen Inhalte lesen | Mein Bereich hat keine Datenbank mit Inhalten; die Datenbankrolle der Verwaltungsseiten hat nach Pflichtenheft auf die Datenbanken der Module keine Rechte | Zugang zum Host und zu den Datenbanken nur für namentlich benannte Personen des Betriebs, mit persönlichem Konto und aufgezeichneten Anmeldungen; Zugriff auf Inhalte nur mit dokumentiertem Anlass (Störung, Wiederherstellung) und Zustimmung der Datenschutzbeauftragten |
| Sicherungen | Eine Sicherung enthält die Inhalte der Module, ggf. im Klartext (die Betriebsdoku jedes Moduls nennt das) | Vorgabe an den Betrieb: Sicherungen verschlüsselt ablegen; Mein Bereich selbst trägt nichts bei (`prefs-db` enthält nur Vorlieben, keine Inhalte) | Schlüssel der Sicherungen getrennt vom Sicherungsziel verwahrt, Zugriff nur für benannte Personen; Wiederherstellung nur mit dokumentiertem Anlass; Aufbewahrungsfristen nach Löschkonzept |

## Prüfen

- Container: `docker inspect` des Dienstes `me-web` zeigt `ReadonlyRootfs: true`,
  keine Mounts außer den lesend eingebundenen Konfigurationsordnern und `/tmp` als
  `tmpfs` (`size=16m`).
- Sitzungsübernahme: In der Verwaltung des Anmeldedienstes fehlt die Funktion
  „Impersonate“. Wird sie dennoch genutzt, verweigert Mein Bereich den Zugang; das
  Audit-Log `papaia.audit` enthält die Zeile mit beiden Kennungen.
