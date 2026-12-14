# Buchungen aus Alt-V2 und Docker vergleichen

Der Vergleich liest zwei isolierte, freigegebene Datenbankkopien. Er führt
keine Anwendungsinitialisierung, Schemamigration oder Steuerberechnung aus.
Dateien mit Schreibprotokoll oder temporären DuckDB-Dateien werden abgewiesen.
Die Hauptdateien müssen vor und nach den Lesetransaktionen denselben SHA-256
und dieselbe Dateiidentität besitzen. Die Zuordnung zu einer konkreten
früheren Laufzeit oder einem Container wird außerhalb des Werkzeugs belegt.

    python -m steuerreport_v2.domain.legacy_booking_comparison \
      --legacy-db /private-test/legacy.duckdb \
      --docker-db /private-test/docker.duckdb \
      --year 2025 \
      --private-report /private-test/vergleich.json

Die Konsole meldet ausschließlich Zähler und Status. Die optionale private
JSON enthält die verwendeten Buchungsreferenzen, Werte und Deltas. Sie muss
neu und außerhalb eines Git-Arbeitsordners angelegt werden. Unter Linux hat
die Datei den Modus 0600. Sie enthält weder Originalzeilen noch Zugangsdaten.

## Gebundene Zuordnungen

Eine automatisch zugeordnete Buchung braucht auf jeder Seite eindeutig
denselben Quellanbieter, Kontokontext, Originaldatei-SHA, Zeilenindex,
Rohobjektinhalt und dieselbe Quellenreferenz. Mehrdeutige oder fehlende
Zuordnungen bleiben offen. Datum, Menge und Symbol können sich zwischen
gebundenen Buchungen unterscheiden und erscheinen als Deltas.

Für einen unabhängig belegten gemeinsamen Kopierstand können zusätzlich
die Optionen --lineage-manifest und --lineage-evidence übergeben werden. Das
JSON enthält genau die Felder version mit Wert 1, legacy_sha256, docker_sha256
und evidence_sha256. Die Nachweisdatei beschreibt die geprüfte gemeinsame
Abstammung beider Kopien, beispielsweise einen dokumentierten Restore mit
gebundenen Originalen. Das Werkzeug prüft alle drei Dateihashes. Die fachliche
Bewertung der Abstammung erfolgt außerhalb des Werkzeugs. Auf dieser Basis
koppelt es identische Canonical-IDs nur zusammen mit derselben Raw-ID,
Import-Batch-ID, Quelle, Zeilennummer und demselben Raw-Inhalt.

Ein natives V1-SQLite-Archiv kann mit --legacy-db und --legacy-job als
Vergleichsseite verwendet werden. Die Job-ID ist ausdrücklich zu wählen.
Jobstatus, Regeln, Berichtsjahr und Anzahl der Ergebniszeilen müssen mit dem
gespeicherten Job-Ergebnis übereinstimmen. In den Vergleich gehen nur
Steuerzeilen dieses Jobs für private Veräußerungen mit privatem Lot ein.
Andere Zeilen desselben Jobs erscheinen als Zähler außerhalb des Vergleichs.
Der betrachtete V1-Datenstand speichert keine einzelnen FIFO-Lots.

Für den vorhandenen Solana-V1-Import nutzt die Zuordnung ausschließlich die
mitkopierte V1-Ereignis-ID und Zeilennummer zusammen mit demselben Inhalt
der Originalzeile. SQLite-Import-Fingerprints werden nicht mit den
Originaldatei-SHAs aus DuckDB gleichgesetzt.

## Vergleichsgrenzen

Das Berichtsjahr filtert Steuerzeilen nach Europe/Berlin. Ereignisse und
FIFO-Lots aller Jahre bleiben sichtbar, sodass die Anschaffung eines
Teilverkaufs im Vorjahr nachvollziehbar bleibt. Steuerzeilen werden über die
gebundenen Verkaufs- und Anschaffungsereignisse je Asset gruppiert. Die
einzelnen Lot-Fragmente bleiben erhalten. Technisch erzeugte Lot-IDs werden
zur Auflösung ihrer Erwerbsbezüge innerhalb derselben Datenbank genutzt.
Verweist eine Steuerzeile auf ein anderes Erwerbsereignis, Datum, Asset, Depot
oder Ursprungslot als das verknüpfte Lot, erscheint der Widerspruch separat.
Bei älteren Schemata ohne wiederholten Erwerbsbezug stammt dieser aus dem Lot.
Bei übertragenen Lot-Fragmenten vergleicht der Bericht auch das belegte
Erwerbsereignis des Ursprungslots. Er gruppiert gleichartige Fragmente und
leitet aus gleichem Datum oder Betrag keine Einzelidentität ab.

Mengen, Anschaffungskosten, Erlöse und Gewinne werden getrennt und exakt als
Dezimalzahlen abgeglichen. Fehlende Kostenwerte, fehlende Lotbezüge und
widersprüchliche Bezüge bleiben auch bei gleichen Jahresbeträgen erkennbar.
Die Summenprüfung umfasst auch Zeilen mit einseitig fehlender Zuordnung.

Bei zwei V2-Datenbanken vergleicht der Bericht zusätzlich die gespeicherte
Haltedauer jeder Steuerzeile. Gleiche EUR-Werte können mit unterschiedlichen
Haltetagen einhergehen. Der Bericht weist diese Abweichung im Positionsvergleich
aus. Die V1-Schnittstelle behält ihren auf Originalbelege gebundenen Umfang.

### Gespeicherte Bewertung expliziter Handelsgebühren

Zwischen zwei V2-Kopien enthält der private Bericht zusätzlich
`trade_fee_comparisons` und `annual_trade_fee_comparisons`. Der Vergleich
bindet den gespeicherten Gebührentoken und die vorzeichenbehaftete Menge
an die Gebührenbewertung derselben Buchung im ausgewählten Steuerlauf. Er
unterscheidet gespeicherte EUR-Beträge von reiner
Mengenbehandlung, fehlendem Preis, fehlender Bewertung und widersprüchlichem
Bezug. Bei Kryptogebühren nennt er die gespeicherte Preisreferenz, sofern
deren Asset, Menge und Zeitpunkt zum Ereignis passen. Der gespeicherte
EUR-Betrag muss zum Produkt aus belegter Menge und gespeichertem Einheitswert
passen, gegebenenfalls mit der Standardpräzision der bisherigen Berechnung.
Ein älterer Belegkatalog ohne die nötigen Felder liefert den Status
`fee_valuation_unavailable`. Der Abgleich ruft keine externen Preise ab und
bewertet keine Gebühr neu.

Ein Einzel-Delta erfordert eine gebundene Buchung mit gleicher Gebührenbasis
und Zuordnung sowie einem gespeicherten EUR-Wert auf beiden Seiten. Die
Jahressicht zählt beide Seiten nach dem Buchungsdatum in Europe/Berlin. Sie
weist bekannte Teilsummen und das Delta der vergleichbaren Paare aus. Mit
fehlenden oder unvergleichbaren Positionen bleibt das vollständige Jahresdelta
leer. Die EUR-Gebührenwerte sind keine zusätzlichen Steuerzeilen. Ihre
Auswirkung auf FIFO und Jahresergebnis bleibt im bestehenden Steuervergleich
sichtbar. Die Konsole gibt nur Anzahlen aus.

Der Umfang umfasst Gebührenfelder von V2-Handelsbuchungen. V1, separate
Gebührenbuchungen, Service-Swap-Gebühren und unabhängige Kurs- und FX-Belege
sind in dieser Auswertung unberücksichtigt.

### Erhalt der Altbestände bei gemeinsamer Herkunft

Mit beiden geprüften Nachweisen zur gemeinsamen Herkunft enthält der private
Bericht zusätzlich `copy_inventory`. Die Prüfung umfasst alle Jahre und
berücksichtigt auch Rohobjekte ohne Ereignis. Sie vergleicht pro Schlüssel
die Quell- und Dateireferenz eines Imports, die Originalzeile einschließlich
Batch und Zeilennummer, Reviewentscheidungen, Korrekturstände, Preiszeilen,
Preisursprünge sowie die Register für Abgabestände, Dateien und Archivaktionen.
Die genauen Spalten legt `_COPY_FIELDS` im [Vergleich](../../src/steuerreport_v2/domain/legacy_booking_comparison.py) fest.
Das Werkzeug hasht die gespeicherten JSON-Texte bytegenau. Es gibt deren
Inhalt nicht aus.

Die Konsole zeigt je Bereich `preserved`, `differences`, `no_legacy_rows`
oder `unavailable`. Der private Bericht nennt erhaltene Anzahlen, abweichende,
fehlende und hinzugekommene Schlüssel. Zusätzliche Zeilen in Docker dürfen
neben einem vollständig erhaltenen Altbestand stehen. Fehlt auf einer Seite
die Tabelle oder eine benötigte Spalte, bleibt der betreffende Vergleich
unverfügbar. Ohne Abstammungsnachweis bleibt `copy_inventory` leer.

`price_ledger` umfasst sämtliche gespeicherten Kurse.
`prices_without_event_quotes` schließt ausschließlich die durch
[DerivedPriceService](../../src/steuerreport_v2/domain/derived_prices.py)
neu erzeugten Zeilen der Quelle `derived:event_quote` aus. Fehlende alte
Preis-IDs bleiben im vollständigen Katalog sichtbar. Ein anderer Kurs
am selben Tag beweist keine identische Kurswahl.

### Derivate im gespeicherten V2-Lauf

`derivative_comparisons` gruppiert die gespeicherten Einzelbewegungen nach
Berichtsjahr in Europe/Berlin, Asset und ursprünglichem Ereignis. Jede
Bewegung bleibt erhalten, auch eine zweite Gebührenzeile in derselben
Währung. Die generierte Zeilen-ID dient keiner fachlichen Paarung.
Der Vergleich prüft Quelle, Quellreferenz und Zeitpunkt zum Ereignis
sowie Menge, gespeicherten Kurs und EUR-Produkt. Ohne eindeutige Bindung
bleiben die beiden Seiten getrennt. Bei fehlender Preisquelle und
gespeicherten Nullwerten bleibt der EUR-Betrag unbekannt.
`annual_derivative_comparisons` leitet die bekannten Einzelwerte und die
Anzahl fehlender Beträge in die Jahreswerte je Asset über.

Die zusätzliche Prüfung des gesamten gespeicherten Derivatelaufs gilt
unabhängig vom gewählten Berichtsjahr. Sie vergleicht die Summe der
gespeicherten Zeilen mit dem Laufwert. `single_rounding_of_products`
bezeichnet den Fall, dass jedes einzelne Produkt aus Menge und Kurs auf
18 Nachkommastellen gerundet der gespeicherten Zeile entspricht und die
einmal gerundete Summe der ungerundeten Produkte exakt den Laufwert ergibt.
Die private Differenz `run_minus_rows_eur` bleibt erhalten. Eine unerklärte
Differenz oder ein widersprüchlicher Bezug führt zu `reconciliation_failed`.
Bei großen Zahlen prüft der Vergleich neben dem vollen Produkt auch die
im Rechendienst übliche Decimal-Präzision von 28 Stellen. Eine gemeinsame
Rechenvariante muss alle gespeicherten Zeilen erklären. Die Prüfung
verwendet keine frei gewählte Toleranz.
Bei fehlender Kursbewertung erscheint `missing_price`.

Der Rechendienst trägt bei der Speicherung desselben Laufs in alle
Derivatezeilen und die Zusammenfassung denselben Erstellungszeitpunkt ein.
Er wird innerhalb jeder Datenbank geprüft. Zwei eigenständige Läufe dürfen
verschiedene Erstellungszeitpunkte haben. Fehlt der Zeitstempel im Lauf
oder in einer seiner Zeilen, erscheint `timestamp_unavailable`. Der
Derivatevergleich entfällt dann und die übrigen Vergleiche laufen weiter.
Ein abweichender Zeitstempel innerhalb eines Laufs, ein widersprüchlicher
Zeilenzähler oder ein mehrdeutiger Lauf führt zu `derivative_run_unbound`.
Die Steuerzeilen haben einen eigenen Status
`tax_line_reconciliation`. Bei Wahl eines V1-Jobs bleibt der Derivatevergleich
außerhalb des Prüfbereichs.

Der Vergleich bestätigt weder die Gleichheit der Rechenmethoden noch eine
vollständige Migration. Dateien außerhalb der Datenbanken, unabhängige
Anbieterkurse, FX-Originale und die fachliche Einkunftsklassifikation
erfordern eigene Nachweise. Archivierte und laufende Abgabestände bleiben
unverändert. Der [Betriebsnachweis vom 14. Dezember](LEGACY_NACHWEISE_2026-12-14.md)
trennt die Archivprüfung von der Prüfung des historischen Steuerlaufs.

## Prüfnachweis Dezember 2026

Eine synthetische Teilveräußerung 2025 verweist testweise auf einen anderen
Kauf aus 2024 mit gleichem Datum und gleicher Bewertung. Der frühere
Vergleich meldete dafür keine abweichende Steuergruppe. Der neue Vergleich
meldet den Widerspruch, während die Jahresbeträge weiterhin übereinstimmen.

Eine getrennte schreibgeschützte Prüfung der gebundenen nativen V2-Kopie
und der zugehörigen Docker-Vergleichskopie fand in den gespeicherten
Steuerläufen keine fehlenden verknüpften Lots und keine Widersprüche beim
Anschaffungsereignis, Datum, Asset oder Depot. Keiner der beiden Läufe
speicherte zusätzliche Ursprungslots. Dieser Befund bestätigt die
geprüften gespeicherten Verknüpfungen innerhalb der Datenbanken.

## Beleggebundene Bitget-Spot-FIFO-Zuordnung

Der Steuerlauf kann eine fachlich geprüfte Bitget-Spot-Saldenkette für ein
bestimmtes Konto und Asset berücksichtigen. Die Review-Entscheidung
`bitget_spot_fifo_receipt_chain` bindet das Konto, das Asset, die vollständige
Liste der Buchungs-IDs in Anbieterreihenfolge und den SHA-256 der Belegkette.
Der Lauf prüft die gespeicherten Originalbuchungen, die Archivzeilen und die
fortlaufenden Salden erneut. Änderungen erfordern eine aktualisierte Prüfung.

Die Kauflose dieser Kette werden für Verkäufe im selben Spot-Konto reserviert.
Bei gleichem Zeitstempel entscheidet die originale Buchungsnummer. Der
erhaltene Token abzüglich der in diesem Token erhobenen Kaufgebühr bestimmt
die Losmenge. Ein aus den Salden belegter älterer Anfangsbestand wird zuerst
verbraucht. Der Lauf weist dessen nicht belegte Anschaffungsbasis für die
offene Teilmenge aus. Die aus Kaufbelegen herleitbaren Teilmengen werden mit
ihren tatsächlichen Kauf-Losen und anteiligen Erlösen ausgewertet.

Der Neuabgleich ersetzt die Verkäufe der geprüften Kette und gibt die dafür
zuvor verbrauchten Losmengen wieder frei. Die übrigen Verkäufe behalten
ihre bisherigen Zuordnungen. Eine Doppelzuordnung eines geprüften
Kaufloses führt zu einem erneuten Belegabgleich.

Für den Vergleich mit V1 bleibt die Zuordnung an dieselben Originalbelege
gebunden. Unterschiede zwischen Losen werden anhand der Importe,
Kontobewegungen und gewählten Bewertungsmethoden geprüft.
