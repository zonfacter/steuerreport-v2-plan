# Stand der Altdatenmigration am 14. Dezember 2026

Die geprüften Originalzeilen und archivierten Abgabepakete sind erhalten.
Der historische Septemberlauf lässt sich anhand der verfügbaren Unterlagen
bisher nur als gespeichertes Ergebnis nachvollziehen.
[Aufgabe 19](https://github.com/zonfacter/steuerreport-v2-plan/issues/19)
betrifft die Ausführungsumgebung und die Arbeitsabläufe.
[Aufgabe 20](https://github.com/zonfacter/steuerreport-v2-plan/issues/20)
verlangt zusätzlich den fachlichen Vergleich auf derselben Rechenbasis.
Beide Nachweise gehören zum [Migrationstracker](https://github.com/zonfacter/steuerreport-v2-plan/issues/8).

## Laufzeit und Bedienung (#19)

| Abnahmepunkt | Befund | Status |
| --- | --- | --- |
| Herkunft der V1-Daten | Das historische Prozessprotokoll bindet den SQLite-Bestand an den Dienst. Die beiden verglichenen Sicherungen sind jeweils durch ihren eigenen Dateihash belegt. | Für den geprüften Ausschnitt belegt |
| Native V2-Datenbank | Der beobachtete Dateizugriff des früheren Dienstes und der Hash der archivierten Datei stimmen überein. Beide gespeicherten Jahresvergleiche nennen den Steuerlauf dieser Kopie. | Belegt |
| Ausgeführte Software | Der frühere Dienst nutzte ein eigenes Frontend mit separater API. Die Laufzeitaufzeichnung benennt die Steuerlauf-ID. Dem Septemberlauf fehlt die Bindung an ein geprüftes Softwarepaket oder die damals geladenen Module. | Offen |
| Methoden und Eingaben | Die FIFO-Bezeichnung ist gespeichert. Im Altlauf fehlen ein belegter Eingabefingerabdruck, die Zuordnung der Swap-Methode und die angewandten Preisbelege je Ereignis. | Teilweise belegt |
| Produktfunktionen und Bedienung | Die [Bedienmatrix](ISSUE19_WORKFLOW_NACHINVENTUR_2026-11-15.md) trennt Benutzeraktion, Persistenz, isolierte Tests und Nachweis im Image. Die folgende Tabelle ordnet frühere Hilfswege ein. | Bekannte Wege dokumentiert |
| Lokale Änderungen und externe Jobs | Die [Betriebsinventur](2026-10-28/feature-parity.md) weist lokale Änderungen aus. Der vollständige Einsatz früherer lokaler Änderungen und zusätzlicher Jobs im Altlauf ist nicht belegt. | Offen |
| Datenschutz und Integrität | Ausschließlich gesicherte Kopien, schreibgeschützte Transaktionen sowie Integritätskontrollen vor und nach dem Lesen. Private Fundstellen und Einzelwerte bleiben lokal. | Für diese Prüfung erfüllt |

Der konkrete neue Anhaltspunkt war der Laufzeitfingerabdruck im
Abgaberegister. Sein Hash stimmt mit den dort gespeicherten Metadaten
überein. Die erfasste Revision entstand **vor** dem Septemberlauf und
verweist auf einen anderen Steuerlauf. In den geprüften Revieweinträgen
fehlt ebenfalls die gesuchte Lauf-ID. Die spätere Nachrechnung ist an die
Datenbankkopie und deren Herkunftsbeleg gebunden. Die darin rekonstruierte
Kursauswahl belegt keine Ausführung der damaligen Module.

Zur Schließung von #19 fehlt ein zeitgleiches Build- oder Modulprotokoll
mit Bezug zum Septemberlauf, einschließlich der damals aktiven lokalen
Erweiterungen und des Bewertungsstands. Ein passender Fund wäre etwa ein
unveränderliches Laufmanifest mit Lauf-ID, Quellbaum, geladenen Erweiterungen,
Methodenrevision und Eingabefingerabdrücken. Ohne neuen Anhaltspunkt ist
keine erneute pauschale Archivrecherche sinnvoll. Ein Neustart des alten
Dienstes würde nur die heute installierten Dateien erfassen.

### Frühere Hilfswege

| Gruppe | Einordnung und heutiger Weg | Grenze |
| --- | --- | --- |
| Früherer Start über `start_v2.sh` und `stop_v2.sh` | Historische Installation. Für Docker gilt die [Inbetriebnahme](../INBETRIEBNAHME.md). | Der Altstart verändert ausgelieferte Dateien und Prozesse. |
| Datei- und Börsenhistorie, Preisergänzungen | Fachbedienung über Importassistent, Quellen und Kursvorschau. Die Bedienmatrix nennt die zugehörigen Dienste und Prüfungen. | Für private Einmalimporte müssen Original, Kontokontext und Zeitraum vorliegen. |
| Skripte für Einzelfallkorrekturen und die damaligen Datenbankkopien | Die gesperrten Aufrufe dokumentiert [#53](ISSUE53_OFFLINE_INTEGRATION_2026-11-15.md). Die Anwendung nutzt Vorschau und Bestätigung. Technische Arbeiten an abgetrennten Kopien bleiben Betreiberaufgabe. | Ein privater Einzelbeleg ergibt keine allgemeine Buchungsregel. Es gibt keine automatische Ausführung alter Reparaturskripte beim Start. |
| Zuordnung von Absendern, Eigenkonten, Anschaffungen, Belohnungen und Programmrückzahlungen | Die zugehörigen privaten Belege und Entscheidungen bleiben beim jeweiligen Datenbestand. Die aktuelle Software prüft ihre Bindung, soweit für die Quelle unterstützt. | Ohne gesicherten Originalbezug bleibt die Entscheidung beim konkreten Fall offen. |
| Datiertes `run_*` zur Analyse, lokale KI-Aufträge und Prüfjobs | Ergänzende Diagnose oder historische Einzelanalyse. Eine laufende Prüfung oder ein tatsächlich verwendeter Vorschlag erfordert ein eigenes Protokoll. | Ein Skript oder eine Service-Datei im Repository belegt keine Ausführung. |
| Sicherung, Wiederherstellung und schreibgeschützter Altvergleich | Betreiber führt die [Sicherung](../DOCKER_BACKUP_RESTORE.md) und den [Offlinevergleich](BUCHUNGEN-ALT-DOCKER-OFFLINE.md) mit Zugriff auf isolierte Kopien aus. | Der reguläre Jahresbericht benötigt keinen KI-Auftrag. |

## Übernahme und Rechenvergleich (#20)

### Was der Vergleich belegt

- **V1.** Die beiden gesicherten SQLite-Dateien haben unterschiedliche
  Dateihashes. Nach Projektion auf Quellbezug, Rohereignis mit Originalinhalt,
  Jobkennung, Jahr, Regelkennung, Regelversion, Konfigurationshash, Jobstatus
  und die vom Adapter gelesenen Steuerzeilenfelder stimmen die sortierten
  Zeilenhashes einschließlich Mehrfachvorkommen überein. Die V1-Jobauswahl
  bleibt explizit. Für die damalige V1-Datei fehlen gespeicherte Einzel-Lose.
- **Alt-V2 gegen die gebundene Docker-Vergleichskopie.** Die Hashes beider
  Dateien und des gemeinsamen Herkunftsbelegs stimmen mit beiden gespeicherten
  Detailvergleichen überein. Die Alt-V2-Ereignisse sind darin vollständig
  zugeordnet. Zusätzliche Docker-Ereignisse, unterschiedliche FIFO-Lose
  und Steuerzeilen bleiben sichtbar. Die Detailwerte erklären die jeweiligen
  Aggregatdifferenzen rechnerisch. Die fachlichen Ursachen sind damit nur
  teilweise geklärt.
- **Zusätzliche Kontrolle der Docker-Kaltsicherung.** Das Sicherungsmanifest
  dokumentiert eine Schreibpause. Sowohl das Sicherungsarchiv als auch die
  darin enthaltene Datenbank wurden gegen ihre Hashes geprüft. Die Lesekopie
  im Arbeitsspeicher war gegen Änderungen versiegelt. Der Vergleich mit
  dem Altbestand bestätigte erneut die übernommenen Rohobjekte, Quell- und
  Dateireferenzen, Reviewinhalte und geprüften Archivverweise.
- **Kurse.** Alle alten Preiszeilen außerhalb der Quelle
  `derived:event_quote` blieben in beiden untersuchten Docker-Ständen
  erhalten. Nur aus Handelsgegenbeinen abgeleitete Preis-IDs fehlen.
  Diese Quelle wird bei der Neuberechnung erneut aufgebaut. Ein neu
  errechneter Kurs hat deshalb keine automatische Identität mit einer
  früheren Preis-ID. Die ursprüngliche Preiswahl im Septemberlauf und die
  dazugehörigen FX-Originale sind weiterhin unvollständig belegt.
- **Derivate.** Die gespeicherten Einzelwerte entsprechen in den geprüften
  Ständen den einzeln auf 18 Nachkommastellen gerundeten Produkten. Die Summe
  der ungerundeten Produkte mit einmaliger Rundung ergibt exakt den
  gespeicherten Laufwert. Die Differenz zur Summe der gespeicherten
  Einzelwerte bleibt sichtbar. Beide Varianten stimmen auf Cent gerundet
  überein.
- **Archiv.** Für alle im Alt-V2-Register hinterlegten Jahrespakete stimmen
  die ZIP-Bytes in der Kaltsicherung mit dem registrierten Hash überein.
  Manifest, Jahreszusammenfassung, Größen und Hashes aller manifestierten
  Dateien passen zum Register. Die Aufstellung der Einkunftsgruppen ist
  enthalten. Dieser Nachweis gilt für die archivierte Revision.

### Was für #20 noch fehlt

1. Das Rechenpaket aus #19 und die damals tatsächlich verwendeten
   Preis-, FX-, Entscheidungs- und Methodenstände müssen demselben Lauf
   zugeordnet sein. Die Gleichheit der FIFO-Bezeichnung allein genügt
   dafür nicht.
2. Beide Varianten müssen mit diesen Eingaben isoliert und unter Einbezug
   der Vorjahre laufen. Zusatzbuchungen und die Folgen korrigierter
   Regeln sind getrennt zu erklären. Fehlende Belege bleiben sichtbar.
3. Für die tatsächlichen Abweichungen sind Veräußerungs- und
   Anschaffungsereignisse, Gebühren, Einkunftsgruppen, Derivate und
   Jahresbeträge einzeln auf die Ursache zurückzuführen. Eine Schließung
   setzt diese fachliche Überleitung voraus.

Die [synthetischen Tests des Offlinevergleichs](../../tests/unit/test_legacy_booking_comparison.py)
prüfen den Vorjahreskauf, den Teilverkauf, fehlende und widersprüchliche
Lotbezüge sowie unveränderte Ergebnisse bei Wiederholung.
Die [ergänzenden Tests](../../tests/unit/test_legacy_derivative_binding.py)
prüfen außerdem die Herkunftsbindung, unverbundene Rohzeilen, getrennte
Geldbewegungen, gegenläufige Deltas, fehlende Kurse, Rundung und
widersprüchliche Summen. Der private Betriebsabgleich verwendete unabhängige
Lesekontrollen und die vorhandenen Detailberichte. Er hat keinen neuen
Steuerlauf erzeugt, keine Abgabeentscheidung getroffen und keine
archivierte Datei geändert.
