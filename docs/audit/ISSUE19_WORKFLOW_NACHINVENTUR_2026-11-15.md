# #19: Nachinventur der Fachbedienwege

Der [Nachtrag vom 14. Dezember 2026](LEGACY_NACHWEISE_2026-12-14.md)
ordnet die früheren Hilfswege ein und dokumentiert, welche Nachweise zur
Laufzeit, Kursübernahme und Archivintegrität inzwischen vorliegen.

Quellinventur an Basis `8f3681d2d12be430cbb627ed731091bf0ba77a3f`.
Keine erneute reale Legacy-DB-, Container- oder Providerpruefung. Die Tabelle
beschreibt implementierte Wege und vorhandenen Testcode, keinen vollstaendigen
neuen Browser-/Produktionsnachweis. #19 und #20 bleiben offen.

| Bereich | Implementierter Weg ohne obligatorische KI | Persistenz / Code | Nachweisgrenze |
| --- | --- | --- | --- |
| Dateiimport | Daten importieren: Datei, Pruefung, ausdrueckliche Freigabe | `ImportAssistantService.execute`, `FileImportWizard.tsx`; Original/Raw und Kontobindung | Keine Vollstaendigkeit aller privaten Altquellen |
| Konten/Historie | Quellen, Quelle hinzufuegen, Einrichten, automatischer Import | `connections.py`, `workspace/SourceWorkspace.tsx`; stabile Connection-ID, Vault | Speichern ist weder erfolgreicher Test noch vollstaendige Historie |
| Preise/FX | Bedarf, budgetierter Abruf, Vorschau, ausdrueckliche Uebernahme, konkrete Belege und Zeitbestaetigung | `historical_prices.py`, `price_admissions.py`, `PriceWorkspace.tsx`, `PriceImportEvidence.tsx` | Importbindung, Zeitbeleg, Methode und Jahresfreigabe getrennt |
| Korrekturen | Datenkorrekturen im manuellen Modus, Vorschau, zwei Bestaetigungen | `ai_changes.py`, `AiChangesWorkspace.tsx`; Overrides und Reviewhistorie, Raw bleibt | Nur unterstuetzte Targets/Felder; keine automatische Alt-Reviewmigration |
| Lots | Steuerjahr: Ursprungslot; Expertenbereich: vollstaendige CSV/API | `tax.py`, `LotOriginDetails.tsx`, `main.tsx` | UI-Stichproben und einzelne CSVs sind kein vollstaendiger Alt-/Neu-Lotvergleich |
| Jahresstatus | Jahresuebersicht: gebundenen Pruefstand ausdruecklich erzeugen/erneuern | `tax_methodology.py`, `YearWorkspace.tsx`; JSON-Artefakt und Latest-Verweis | Erzeugung ist keine fachliche Freigabe |
| Berichte | Jahres-HTML/ZIP/Checkliste/PDF und archivierte Vorschau | `tax_year_pdf_reports.py`, `TaxYearPdfReports.tsx`; begrenzte PDF-Teile/Register | Jahres-PDF bleibt Vorschau; globale Exporte nicht automatisch jahresgefiltert |
| Archive/Restore | Abgabestand archivieren, Nutzung bestaetigen, Paket herunterladen; Restore ueber Betreiber-CLI | `tax_filing_snapshots.py`, `scripts/docker_state_v2.py` | Restore benoetigt Hostzugriff, aber keine KI; realer Restore/Rollback nicht neu belegt |

Vorhandene gezielte Tests: `test_guided_file_import.py`, `test_connections.py`,
`test_historical_price_workflow.py`, `test_price_admissions.py`,
`test_ai_changes.py`, `test_lot_origin_implementation.py`,
`test_migration_readiness.py`, `test_tax_year_pdf_reports.py`,
`test_tax_filing_snapshots.py`. Eine vorhandene Probe beweist nicht automatisch
ihren aktuellen Lauf; ausgefuehrte Nachweise stehen im jeweiligen Auditbericht.

## Offener Produktpfad #52

Der klassische `TaxFilingSnapshotPanel` und seine HTML-/CSV-Ausgaben vergleichen
weiterhin sechs Aggregate. Der vorhandene separate Auditdienst berechnet
partielle Positionsdeltas, wurde in dieser Nacharbeit integritaetsseitig
abgesichert und kennzeichnet seinen Umfang ausdruecklich als partiell.
Im gelesenen Frontend gibt es keinen gezielten `filing-audit-report`-Bedienweg.
Ein allgemeiner Expertenexport oder eine Paritaetsstichprobe ersetzt ihn nicht.

Naechste vertikale Erweiterung: Referenz/Jahr waehlen, versionierte und
manifestierte Ereignis-/Ursprungslot-/Tax-Line-Details lesen, eindeutige Paare
und Unklarheiten anzeigen, gegenlaeufige Einzelbetraege exakt ueberleiten und
denselben Umfang exportieren. Historische IDs und Belegluecken nicht erfinden.
Normale Fachbedienung, administrativer Restore und reale Legacyparitaet sind
drei verschiedene Abnahmescopes.

## Weiter offene Betriebsbindung

Die Oktober-Inventur und `LEGACY_PARITAET.md` sind historische Belege. Ein
Dateiname, aktueller HEAD oder Prozess-CWD beweist weder die geladene
Python-Modulversion noch die gerade benutzte finanzielle Datenbasis.
`ops_inventory.py` wurde nicht blind erneut ausgefuehrt: es enthaelt aktive
Host-/HTTP-Aufrufe und historische Zielpfade. Keine Finanz-DB wurde fuer diese
Nachinventur geoeffnet oder kopiert. Keine Produkt-/Migrationsfreigabe.

## Nachprüfung am 9. Dezember 2026

Ein historisches Prozessprotokoll vom 29. November verbindet den nativen
V2-Dienst auf Port 8010 während einer tatsächlichen Abfrage mit der
geöffneten DuckDB. Die archivierte Kopie stimmt mit dem protokollierten
Dateihash überein. Die Nachprüfung fand den nativen V2-Dienst deaktiviert
und ohne laufenden Prozess.

Der gespeicherte Altlauf nennt die FIFO-Methode. Für seine konkreten
Kurs- und FX-Eingaben und die zum Laufzeitpunkt geladenen Module fehlen
weiterhin vollständige Fingerabdrücke. Der getrennte Buchungs- und
Losvergleich belegt erhaltene Originalzeilen und gespeicherte Ergebnisse.
Für die vollständige Abnahme fehlen außerdem noch die Klassifikation
einzelner früherer Sonderabläufe und deren Bediennachweise.

## Produkt- und Prüfnachweis am 13. Dezember 2026

Die Fachbedienwege wurden gegen `main` (`8c4fd10b19926c585e9897753f476f3e756d5288`) und den erfolgreichen CI-Lauf von PR #107 abgeglichen. Der geprüfte PR-Stand `98ee329` und der Merge-Commit haben denselben Git-Baum. Die Browserprüfungen liefen mit synthetischen Daten. Im gebundenen Image liefen der synthetische CSV-Import, FIFO und Jahresauswertung bis PDF und Archiv-ZIP über die regulären APIs. Nach dem Neustart blieben Berechnung und Paket-Hashes erhalten. Ein eigener isolierter Restore prüfte die Sicherung einschließlich Vault. [CI-Lauf](https://github.com/zonfacter/steuerreport-v2-plan/actions/runs/49036654114) · [Image-Prüfung](../../scripts/check_container_user_path_v2.py)

| Fachschritt | Regelmäßiger Bedienweg | Browser- oder Backendprobe | Prüfung im Image | Offener Legacy-Nachweis |
| --- | --- | --- | --- | --- |
| Dateiimport und Abdeckung | Importassistent mit Quellwahl, Vorschau und Bestätigung; Originale und Kontobindung bleiben gespeichert | MEXC-Dateiassistent gegen isoliertes Backend; Bitget-Importregressionen im Backend | Manueller CSV-Import mit Originalhash, Vorschau und Übernahme | Abdeckung aller im Altlauf verwendeten Quellen und Entscheidungen |
| Konten und Historie | Quellen einrichten, testen, Historienauftrag prüfen und Übernahme freigeben | Wallet-Einrichtung und Historienfreigabe gegen isoliertes Backend | Synthetische Vault-Daten gespeichert und nach Neustart verifiziert | Vollständigkeit historischer Unterkonten, Zeiträume und Providerbelege |
| Preise und FX | Jahresbedarf, Anbieterbudget, Vorschau und ausdrückliche Übernahme; Originale und Zeitbelege ergänzen | Historische EUR-Preise und manuelle Preiszulassung gegen isoliertes Backend; Zeitbeleg und Archivvorschau im Browser | Fehlender Preis erscheint als Hinweis im Jahreslauf | Konkrete Kurs- und FX-Eingaben des Altlaufs; beleggebundene V1-Cache-Übernahme in #44 |
| Manuelle Korrekturen | Datenkorrektur mit Originalkontext, Vorschau und Bestätigung; veraltete Entwürfe neu binden | Review-Kontext gegen isoliertes Backend und manuelle Neubindung mit simulierten Antworten | In dieser Probe offen | Welche alten Korrekturen Einzelfallentscheidungen waren und welche als allgemeine Regeln vorliegen |
| FIFO-Lose | Steuerjahr und Ursprungslose; fachlicher Detail- oder CSV-Export | Losdetails im Browser und Offset-/Vorjahresfälle im Backend | Teilveräußerung mit Losrest, Anschaffungswert und Erlös | Vergleich des aus denselben belegten Eingaben neu berechneten Alt- und Docker-Laufs |
| Jahresstatus | Gebundenen Prüfstand im Steuerjahr erzeugen; fachlichen Status und Hinweise ansehen | Backend-Prüfungen zur Methodenbindung; archivierte Bewertungsansicht im Browser | Jahresstatus, Preis-/Lot-Hinweise und Erhalt des Berechnungslaufs nach Neustart | Methodenrevision und Entscheidungsstand des Altlaufs |
| Berichte und Archiv | Jahres-PDF und ZIP, Abgabestand archivieren; gebundenen Detailvergleich in JSON oder Markdown herunterladen | Backend-Prüfungen zu PDF, ZIP und Archiv; Detailaudit-Panel und Archivansicht im Browser | PDF und Referenz-ZIP mit gebundenem Lauf und unveränderten Hashes nach Neustart | Historische Abgabepakete einzeln zu ihrem Lauf zuordnen und mit Originalhash prüfen |
| Sicherung und Restore | Betreiber führt Sicherung, Integritätsprüfung und isolierten Restore mit dem CLI-Helfer aus | Backend-Prüfungen zu Archivgrenzen und Fehlerpfaden | Getrennter Offline-Restore mit Katalog-, Vault- und Neustartprüfung | Historische native Eingabestände brauchen ihren eigenen Nachweis |

Das in der November-Inventur offene Detailaudit ist inzwischen im Jahresbereich bedienbar. Issue #52 ist geschlossen. Der gebundene Detailbericht weist seinen tatsächlichen Vergleichsumfang aus. [#52](https://github.com/zonfacter/steuerreport-v2-plan/issues/52)

### Frühere Sonderabläufe zuordnen

- **Fachfunktion verfügbar:** Datei-/Kontobindung, Preisvorschau mit Originalbelegen, manuelle Korrekturen und die detailgebundene Jahresprüfung laufen über die Anwendung. Die zugehörigen Bediennachweise stehen in der Tabelle.
- **Bewusst Betreiberaufgabe:** Portable Sicherung und Wiederherstellung sowie der schreibgeschützte Vergleich zweier privater Datenbankkopien laufen über dokumentierte CLI-Werkzeuge. Dafür sind Host- oder Dateizugriff erforderlich. [Docker-Backup und Restore](../DOCKER_BACKUP_RESTORE.md) · [Offlinevergleich](BUCHUNGEN-ALT-DOCKER-OFFLINE.md)
- **Private Einzelfallbelege:** Originaldateien, Adress- und Kontozuordnungen und damalige Korrekturentscheidungen gehören zum jeweiligen Bestand. Produktregeln prüfen die vorhandenen Belege. Noch offene Zuordnungen bleiben als Prüfstatus am konkreten Datensatz.
- **Weitere Inventur erforderlich:** Für ein früheres Hilfsskript oder einen lokal betriebenen Job ohne gesichertes Ausführungsprotokoll bleibt die Verwendung offen. Historische Skripte ersetzen keinen Beleg dafür, auf welchem Daten- und Methodenstand ein Altlauf gerechnet hat.

### Abnahmegrenze für #19 und #20

Für **#19** zählen Datenbankbindung, geladene Software und verwendete Bewertungseingaben als getrennte Belege. Die Nachprüfung vom 9. Dezember bindet die historische Datenbankdatei an den beobachteten nativen V2-Abruf und nennt die im Altlauf gespeicherte FIFO-Methode. Für den verbleibenden Laufzeitnachweis braucht es ein zeitgleiches Build-/Modulprotokoll oder ein zum Lauf gebundenes Paketmanifest. Für den Bewertungsnachweis braucht es die zum Lauf gebundene Kurs-/FX-Tabelle oder die ursprünglichen Anbieterbelege mit konkreter Zuordnung zum Bewertungsplan. Der damalige Prozess ist deaktiviert. Ein neuer Suchlauf setzt einen konkreten zusätzlichen Protokoll- oder Archivfund voraus. [#19](https://github.com/zonfacter/steuerreport-v2-plan/issues/19) · [PR #99](https://github.com/zonfacter/steuerreport-v2-plan/pull/99)

Für **#20** werden zwei Vergleichsmodi getrennt dokumentiert. Alt-V2 gegen Docker kann gebundene Ereignisse, gespeicherte Lots, Haltedauer und Steuerzeilen vergleichen. Der V1-Adapter vergleicht beleggebundene private Veräußerungszeilen des gewählten Jobs. V1 speichert keine einzelnen Original-FIFO-Lose. Für explizite V2-Handelsgebühren kann der Offlinevergleich die im Steuerlauf gespeicherte EUR-Bewertung an die gebundene Buchung koppeln und Jahressummen überleiten. V1- und separate Gebührenbuchungen, externe Preis-/FX-Originale, Einkunftsgruppen, Derivate und externe Abgabepakete brauchen ergänzende Nachweise. [#20](https://github.com/zonfacter/steuerreport-v2-plan/issues/20) · [Offlinevergleich und Eingabebindung](BUCHUNGEN-ALT-DOCKER-OFFLINE.md)

Der in #20 protokollierte Helium-Gebührendoppelabzug ist als eigener Regressionstest abgedeckt. Er prüft beide Importreihenfolgen unmittelbar nach beiden Batches und nach Wiederholung. Ein erkennbar neuer Originalkonflikt bleibt ein eigener Befund. [Regressionstest](../../tests/unit/test_helium_legacy_transfer_fee.py)

Für diesen Nachtrag wurden 44 synthetische Tests des Offlinevergleichs, der Vorjahres-FIFO-Basis, der gegenläufigen Positionsdeltas und der Helium-Gebühren erneut ausgeführt. Alle bestanden.

Sobald ein neuer Beleg die fehlenden Eingaben und den Methodenstand bindet, können die bestehenden Vergleichswerkzeuge auf konsistenten privaten Kopien wiederholt werden. Jede offene Differenz erhält einen Status für fehlende Zuordnung, fehlenden Beleg, belegten Methodenunterschied oder technischen Fehler. Der Vergleich prüft die exakte Überleitung der Dezimalwerte und bindet die Ergebnisdatei an die verwendeten Kopien. Die öffentlichen Prüfprotokolle enthalten nur den Abdeckungsstatus. Beide Issues bleiben offen.
