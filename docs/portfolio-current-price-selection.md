# Portfolio, Kursdeckung und Ledger-Historie

Der aktuelle Portfolio-Snapshot und sein Bewertungs-Audit waehlen aus dem
vorhandenen Preisledger. Es gibt keinen Anbieterabruf und keine Schreibaktion.
Die Auswahl verwirft Preise nach dem Bewertungszeitpunkt, nichtpositive Preise
und Quellen mit dem Praefix `derived:event_quote` (ohne Beachtung von
Gross-/Kleinschreibung und fuehrendem oder abschliessendem Whitespace). Ein
vorheriger geeigneter Preis bleibt verwendbar, auch wenn er veraltet ist.

Die Auswahl betrachtet geeignete Kurse je Asset und Zeitstempel gemeinsam.
Unterschiedliche EUR-Werte am jüngsten Zeitpunkt lassen die Position unbewertet.
Bei übereinstimmenden Werten wird ein Eintrag nach gespeicherter Confidence,
normalisiertem Quellennamen, Originalquellennamen und Preis-ID ausgewählt.
Die Diagnose nennt Anzahl und Konfliktstatus am jüngsten und am vorherigen
Zeitpunkt. Ein früherer Kurs für den Vergleich muss am unmittelbar vorherigen
geeigneten Zeitpunkt liegen und eindeutig sein. Bei einem Konflikt dort
entfallen Vergleichskurs und Deltas. Die Reihenfolge für übereinstimmende
Preise dient der reproduzierbaren Darstellung ihrer Herkunft.

## Anzeige im Dashboard

Fehlende Preiszeilen, verworfene Preiszeilen und widersprüchliche Kurse
werden getrennt ausgewiesen. Verworfene Kandidaten zeigen verfügbare Gründe
wie einen zukünftigen Zeitpunkt, einen ungültigen Wert oder die Ableitung aus
einer Einzelbuchung. Bei einem vollständig unbewerteten Bestand zeigt die
Oberfläche die fehlende Bewertungsgrundlage an. Die API-Summe bleibt die
Summe der bewertbaren Positionen.

Die zusätzliche Spalte für Marktbeobachtungen zeigt den gespeicherten EUR-Kurs
je Einheit mit Anbieter-Kurszeit, Abrufzeit und verfügbarer EUR-FX-Referenz.
Beobachtungen mit belegter Kurszeit sind nach mehr als 72 Stunden veraltet.
Der angezeigte Bewertungswert und die Ledger-Historie verwenden weiterhin ihre
bisherigen Preisquellen. Das Dashboard ruft Marktbeobachtungen lesend ab.
Im Preisbereich stehen der manuelle Abruf und der ausdrücklich zu aktivierende
[Tagesabruf](MARKTPREISE_TAGESABRUF.md) zur Verfügung. Beim Öffnen der
Oberfläche wird kein externer Kursauftrag ausgelöst.

## Zeitraum und Mengenquelle

Im Dashboard bietet **Ledger-Historie** ein Kalenderjahr oder die letzten
7, 30, 90 oder 365 Tage bis heute. Der ausgewählte Zeitraum bleibt in der URL
erhalten. Er ist unabhängig vom Steuerjahr. Die Tagesgrenzen gelten in UTC.
Auch bei einem ausdrücklich angefragten heutigen oder zukünftigen Ende
berücksichtigt der letzte Punkt nur bis zur Abfrage belegte Ereignisse
und Kurse. Anfang und Ende bleiben bei weniger angezeigten Punkten erhalten.
Die angezeigten Stichtage sind einzelne Ledger-Bewertungen. Die separate
Marktkurshistorie enthält nur tatsächliche Beobachtungen.

Bei einer unvollständigen Bewertung wird ein vorhandener Teilwert benannt.
Sind alle Positionen ohne Kurs, erscheint keine vermeintliche Nullbewertung.
Die Kurve unter Stichtage lässt unvollständige Punkte aus und trennt die
Linie an diesen Lücken. Ein belegter Saldo von null bleibt darstellbar.

Die Bestandsansicht nennt die verwendeten Mengenquellen je Asset. Ein
zusätzlich gemeldetes Wallet-Symbol ohne Bestandsbuchung und ohne Preiszeile
steht als Hinweis außerhalb der Portfolio-Summe. Unter **Mit Quellen
abgleichen** kann der Benutzer die Herkunft prüfen. Das verhindert, dass
etwa ungeprüfte Spam-Token als Eigentum behandelt werden. Ein in der Zukunft
liegender Live-Stand darf vorhandene Bestandsmengen nicht ersetzen.

Ein expliziter historischer Preisimport oder das Entfernen eines Preises
verwirft bisherige Antworten aus dem Zwischenspeicher. Parallel begonnene
Lesevorgänge können die veraltete Antwort danach nicht erneut dort ablegen.
Ein Marktpreisabruf aktualisiert nur seine eigene Ansicht.

## Bewertungsabdeckung und Frische

Der Snapshot behaelt `total_value_eur` als Summe bewerteter Positionen. Bei
fehlenden oder widersprüchlichen Preisen für enthaltene Positionen ist sie ein Teilwert.
`valuation_coverage_status` ist `partial`, `total_value_semantics` erklaert
die Summe, Positionen behalten `null` als Preis und Wert, und
`missing_price_assets` nennt die Assets einschliesslich ausgeschlossener Konten.
Position und Assetübersicht weisen widersprüchliche Kurse mit `price_conflict`
aus. Das Dashboard zeigt den Teilwert und kennzeichnet betroffene Assets.
Der Abdeckungsstatus bezieht sich nur auf enthaltene Positionen. Die Kontosummen
weisen `unpriced_position_count` aus. `price_selection_diagnostics` zaehlt je
enthaltenem oder ausgeschlossenem Snapshot-Asset Kandidaten und Ablehnungen;
die Ablehnungszaehler koennen sich ueberschneiden. Eine leere Bestandsliste
wird als `empty` ausgewiesen.

`valuation_coverage_status=complete` bedeutet nur, dass fuer alle enthaltenen
Positionen ein nicht ausgeschlossener Preis verwendet wurde. Dies ist weder
Frische noch eine Freigabe als aktueller Marktwert: Auch ein jahrealter Preis
kann die Abdeckung vervollstaendigen. Der vorhandene `asset_summary.price_status`
kennzeichnet das Preisalter separat als `fresh`, `stale` oder `outdated`;
EUR hat den Status `fiat`, nicht bewertete Positionen `missing`. Die bestehende
Altersschwelle und die separate UI-Auswertung werden hier nicht veraendert.
`fresh` beschreibt nur die gespeicherte Zeit im Preisledger. Die separate
Marktbeobachtung zeigt sowohl den Anbieterzeitpunkt als auch die Abrufzeit.

## Auswirkungen und Mengenbasis

- Der Snapshot nutzt Balance-Ledger-Positionen mit den bestehenden Live-Ankern
  fuer die betreffenden Wallets und Boersen. Er ist weder ein reines Ledger-
  Stichtagsbild noch ein vollstaendiger, synchroner Live-Bestandsnachweis.
  Konten- und Anchor-Ausschluesse bleiben unveraendert.
- Das Bewertungs-Audit nutzt die gefilterte Snapshot-Auswahl auch fuer den
  vorherigen Kurs und uebernimmt Abdeckungsstatus und Summenbedeutung.
  Aggregierte Preiswertdeltas werden nur bei vollstaendigem Vergleich angegeben.
  Die eingebettete virtuelle Wallet verwendet dieselbe
  Preisauswahl, aber ihre eigene bestehende FIFO-Lot-Mengenbasis.
- Die Token-Risikoauswertung und der Portfolio-Paritaetsvergleich konsumieren
  den Snapshot und koennen deshalb andere Wert- oder Fehlpreisangaben liefern.
  Bei `partial` meldet der Paritaetsvergleich die EUR-Gesamtsumme als
  `missing_v2` und laesst Wert und Differenz offen. Das gilt auch bei einer
  Nullreferenz und bei Einzelwerten mit unbewerteten Positionen unter demselben
  kanonischen Asset und Konto. Mengen bleiben vergleichbar. Fuer ein tatsaechlich
  leeres Portfolio ist die EUR-Gesamtsumme null. Die Abdeckung sagt nur aus, ob
  die enthaltenen Positionen bewertet sind. Die Kursfrische wird separat angezeigt.
- Die aktuelle Mengenprojektion im Steuerdienst und die Quellenregistrierung
  lesen Snapshot-Positionen. Diese Aenderung ersetzt weder ihre Mengenregeln noch
  die historischen Ledger-Stichtags- oder Steuer-/FIFO-Preisregeln.

## Grenzen

- Die bestehende historische Same-Day-Preisregel, Steuer-/FIFO-Methodik,
  Preisledger-Imports und `GET /api/v1/prices/latest` bleiben unveraendert.
- Andere Read-Models, etwa der eigenstaendige Trennungsbericht und Dienste,
  die weiterhin `latest_price_points` verwenden, sind nicht durch diese
  Snapshot-Aenderung abgesichert. Ihre Werte duerfen nicht als Nachweis
  einheitlich gepruefter aktueller Marktpreise verstanden werden.
- Die Auswahl weist Kurszeit und Abrufzeit, FX-Alter, Quellenzuverlässigkeit
  und Contract-/Mint-Identität weiterhin nicht unabhängig nach. Dafür gelten
  die jeweiligen Nachweise und Prüfregeln des verwendeten Anbieters.
- Die historischen API-Felder bleiben erhalten; die neuen Diagnose- und
  Vollstaendigkeitsfelder sind additive Vertragserweiterungen. Bestehende
  Clients muessen sie auswerten, um Teilwerte als solche darzustellen.
