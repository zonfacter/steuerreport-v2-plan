# Vom ersten Import bis zum Jahresbericht

Diese Anleitung gilt für den Docker-Releasekandidaten 0.2.0rc52.
Ein herunterladbares Paket, eine bestandene Softwareprüfung und eine
fachlich geprüfte Steuererklärung sind drei getrennte Ergebnisse.

## Einen Bestand prüfen

1. **Einrichtung.** [Installation](INBETRIEBNAHME.md) und geschützten
   Datenpfad prüfen. Für einen reinen Dateiimport sind keine API-Schlüssel
   erforderlich. Vor einer Aktualisierung das Volume mitsamt Einstellungen
   und Vault sichern und den [Restore](DOCKER_BACKUP_RESTORE.md) isoliert
   prüfen. Den alten Container mit seinem Datenstand für den Rückweg behalten.
2. **Quellen und Import.** Jede Wallet und jedes Börsenkonto eindeutig
   zuordnen. Originaldatei, Zeitzone, Zeitraum und Vorschau kontrollieren.
   Bei Überlappungen die vorhandenen Rohzeilen und die Belegspur prüfen.
   Ein erneuter Import derselben Quelle darf den Bestand nicht erhöhen.
   Die [Importhilfe](IMPORTFORMATE.md) beschreibt die unterstützten Formate.
   Bei Bitget den USDT-M-Bereich von Spot und Margin trennen. Bei einer
   Liquidation die ausgewiesene Gebühr mit dem Kontobeleg abgleichen.
   Beim Bitget-Supportexport das Spot-Finanzbuch und die Ausführungen
   derselben Verbindung mit UTC+08:00 zuordnen. In beiden Reihenfolgen prüfen.
   Die Ausführungsdatei allein darf keinen Bestand erzeugen. Das Finanzbuch
   liefert die Mengen und die in der jeweiligen Währung abgezogene Gebühr.
   Bei vollständiger Übereinstimmung aller Bewegungen einer Kontosekunde
   muss jede Ausführung ihren eigenen Preis behalten. Sonst bleiben die
   einzelnen Beträge sichtbar und die Zuordnung offen. Frühere Importe ohne
   Kontobindung mit demselben Finanzbuch nicht ein zweites Mal einspielen.
   Dafür steht der [Abgleich des Altimports](BITGET_SPOT_ARCHIV.md)
   auf einer isolierten Datenkopie zur Verfügung.
   Bei älteren Solana-RPC-Zeilen die erste Signatur, den ersten
   signierenden Schlüssel und die Gebühr in Lamports am
   [Transaktionsbeleg](https://solana.com/developers/docs/core/transactions/transaction-structure)
   prüfen. Bezahlt ein anderer Teilnehmer die belegte Netzwerkgebühr,
   bleibt sie beim eigenen Konto ohne Abzug. Daraus allein folgt keine
   Aussage zur Herkunft der Token. Eine frühere neutrale Nullbuchung
   wird bei fehlender Zuordnungsdatei nur für dieselbe Rohzeile, Signatur,
   Referenz und Buchungszeit mit passendem Gebührenbeleg wiederverwendet.
   Eine ausdrücklich geleerte Liste hebt die frühere Zuordnung auf.
3. **Portfolio → Preise.** Die [Mengenquelle und Kursdeckung](portfolio-current-price-selection.md)
   für jede Position lesen. In der Ledger-Historie ein Jahr oder einen
   Zeitraum bis heute wählen. Fehlende Kurse lassen Lücken im Verlauf.
   Der [Tagesabruf](MARKTPREISE_TAGESABRUF.md) ist anfangs ausgeschaltet.
   Ein manueller Marktpreisabruf startet keine Steuerberechnung.
4. **Historische Belege.** Bei Kauf, Verkauf, Tausch und Gebühren Menge,
   Handelsgegenbein, Gebührenwährung sowie Beleg- und Kurszeit je
   Buchung prüfen. Tageswerte sind als solche zu behandeln. Bei
   [V1-Archivpreisen](market-prices-native-docker.md) Assetidentität,
   USD-Original und EUR-Wechselkursbeleg vor der Übernahme prüfen.
   Ändert sich eine Eingabe oder der Preisbedarf, die Vorschau erneuern.
   [Historische Bewertung](HISTORISCHE_EUR_PREISE.md) und
   [Stichtag](STICHTAG_ZEITBELEGE.md) haben eigene Nachweise.
5. **Hinweise und Steuerjahr.** Herkunft, Anschaffung und Gebühren
   ungeklärter Buchungen prüfen. Bei Transfers Ausgang, Eingang und
   übernommene FIFO-Lose einschließlich der Vorjahre vergleichen.
   Bei [Helium und Jupiter](HELIUM_UND_JUPITER.md) auf eine ausstehende
   Neuberechnung achten. Nach dem Wiederaufbau betroffene Erträge, die
   interne Auftragsreserve und die Rückkehr der ursprünglichen Lose prüfen.
   Bei ausgeführten Aufträgen die Entnahmen je Reserve, Nettozugang,
   Provision, Teilrückzahlung und Kontomiete einzeln nachweisen. Die
   Wallet-Vorschau v53 unterscheidet Journalhinweise von bestätigten
   Überträgen. Gebühren, Erträge und zwei positive Onchain-Zugänge
   begründen keinen Gegenabgang. Steht ein Journalvorschlag im Bericht,
   Kontoinhaber und Gegenbuchung gesondert prüfen. Ein Börsenbeleg zu
   einer anderen Transaktion schließt eine offene Herkunft nicht.

   Für Binance werden die Spot-Einträge mit Einzahlungs- oder Kaufhistorie
   je Token und Menge verglichen. Als Vorschlag kommt nur ein eindeutiges
   Paar innerhalb einer Minute mit passenden Belegfeldern infrage.
   Beim Kauf muss die Transaktionskennung im Journal stehen. Mehrere
   Benutzerkennungen oder konkurrierende Buchungen verhindern diesen
   Vorschlag. Bei Funding und Spot ist ein Fiatkauf desselben Kontokontexts
   höchstens einen Tag lang als möglicher Ursprung sichtbar. Diese Fenster
   dienen der Suche und begründen keine steuerliche Entscheidung.

   Für zwei ältere Formate gibt es gesonderte Prüfungen. Bei einer
   gemeinsamen Einzahlungs- und Spot-Datei ist zusätzlich ein manueller
   Nachweis mit derselben Transaktionskennung erforderlich. Beim alten
   HNT-Import ohne eigene Spot-Belegzeile müssen der Abgang der eigenen
   Wallet, der Tracker-Eintrag und der Binance-Beleg zusammenpassen.
   Eine fehlende referenzierte Belegzeile oder widersprechende Angaben
   lassen sich so nicht ersetzen. Auch diese Hinweise bleiben Vorschläge.

   Für eine direkte [Token-Ausgabe auf Solana](https://solana.com/developers/docs/tokens/basics/mint-tokens)
   zeigt der Methodenbericht bei passendem Original den Hinweis „MintTo“.
   Die gruppierte Belegprüfung unter
   `GET /api/v1/tax-years/{year}/wallet-fifo-provenance-closure` nennt den
   Token und die Anzahl. Der Nachweis umfasst Signatur, Zeitpunkt, Mint,
   Empfängerkonto, Betragsänderung und die gespeicherte Prüfkennung.
   Ausgabegrund und wirtschaftlichen Wert je Token klären. Die Anwendung
   leitet daraus keinen eigenen Übertrag und keine Wertlosigkeit ab.
   Die Prüfung umfasst die vollständige Herkunftsliste,
   auch wenn die Vorschau höchstens 1.000 Transferdetails zeigt.


   Nach einer sachlichen Änderung das Jahr neu berechnen und den
   Methodenstand an die aktuellen Eingaben binden. Ein kleiner Rest
   bleibt nachvollziehbar. Fehlende Anschaffungskosten werden durch
   eine Anzeige mit gerundeten Beträgen nicht belegt.
6. **Export.** Jahr auswählen, PDF-Vorschau oder Belegpaket anfordern.
   Offene Prüfpunkte lesen und den Export ausdrücklich bestätigen.
   Auftrag und Warnungen kontrollieren. Für den Vergleich die Laufkennung
   des PDF-Manifests mit der des Pakets abgleichen und die Prüfsummen
   der archivierten Dateien kontrollieren. Eine Vorschau mit offenen
   Belegen bleibt eine Vorschau. Ältere Abgabestände behalten ihre eigene
   Bindung.

## Was die technischen Prüfungen abdecken

| Bereich | Reproduzierbarer Nachweis |
| --- | --- |
| Herkunft und Wallet-FIFO | [Teilbelege, Kontentrennung und Listengrenze](../tests/unit/test_tax_methodology.py) sowie [MintTo und Binance-Journal](../tests/unit/test_wallet_fifo_coverage.py) |
| Bitget USDT-M | [Long und Short, Rohbeleg, Vorzeichen und Reimport](../tests/unit/test_bitget_product_routes.py) |
| Bitget Spot | [Finanzbuch, Ausführungen, Mehrfachausführung, Gebühren und Reimport](../tests/unit/test_bitget_support_postings.py) |
| Importarchiv | [Kontozuordnung, Dateihash und Trennung der Belegkopien](../tests/unit/test_archived_import_roles.py) |
| Dashboard | [Zeitraum und Abdeckung](../tests/unit/test_portfolio_history_today.py), [Browsernavigation](../frontend/tests/dashboard-navigation.browser.mjs) |
| Aktuelle Kurse | [Tageswechsel, Budget, Abbruch und Wiederanlauf](../tests/unit/test_market_schedule.py), [Container und Browser](../scripts/check_market_schedule_v2.py) |
| Historische Preise | [Identitätskonflikte und geänderte Originale](../tests/unit/test_price_identity_and_original_guards.py), [Bedienung](../scripts/check_historical_prices_browser_v2.py) |
| Investitions- und Ertragsdaten | [Vergleich von Altbestand und Docker](audit/BUCHUNGEN-ALT-DOCKER-OFFLINE.md) und [Bindung der Derivate](../tests/unit/test_legacy_derivative_binding.py) |
| Jahresbericht und Neustart | [Import, FIFO, PDF, ZIP und Archiv](../scripts/check_container_user_path_v2.py) und [Isolationsprüfungen](../tests/unit/test_container_user_path_guards.py) |
| Softwarepaket | [Auslieferbare Anleitungen und Vorlagen](../tests/unit/test_software_release.py) |

Der Container-Test der [CI](../.github/workflows/ci.yml) startet ein
an die Revision gebundenes Image mit anonymem Testvolume, ohne
Netzwerkzugang. Er importiert einen synthetischen Kauf über 100 EUR
und einen Teilverkauf über 60 EUR. Erwartet werden 40 EUR anteilige
Anschaffungskosten, 20 EUR Differenz und 60 EUR verbleibende Kostenbasis.
Ein separater Verkauf ohne Kurs und Herkunft prüft den Warnpfad.
Nach dem Neustart muss derselbe Rechenlauf mit unveränderten Archivdaten
vorliegen. Chromium lädt die tatsächlich ausgelieferte Oberfläche und
die archivierte PDF-Datei über den internen HTTP-Dienst. Der Test
vergleicht den Datei-Hash mit dem vorherigen Manifest. Der Prüfbericht
steht im CI-Artefakt `docker-layer-proof` unter `user-path-*.json`.
Der Test darf ausschließlich auf einer leeren Testinstallation laufen.

## Was offen bleibt

Der [Migrationsnachweis](audit/LEGACY_NACHWEISE_2026-12-14.md) trennt
erhaltene Rohdaten, nachgerechnete Summen und fehlende Unterlagen.
Für [#19](https://github.com/zonfacter/steuerreport-v2-plan/issues/19)
fehlt die verlässliche Bindung der damaligen Rechenversion an den
historischen Lauf. Für [#20](https://github.com/zonfacter/steuerreport-v2-plan/issues/20)
fehlen die vollständigen damaligen Eingaben samt Kurswahl und die daraus
folgende Überleitung auf dieselbe Rechenbasis. Der [Migrationstracker #8](https://github.com/zonfacter/steuerreport-v2-plan/issues/8)
bleibt bis zu diesem Abgleich offen. Neue Belege zuerst lokal prüfen
und dem konkreten historischen Lauf zuordnen. Sicherungen aus demselben
Bestand allein können die fehlende Herkunft nicht erklären.

Für [#46](https://github.com/zonfacter/steuerreport-v2-plan/issues/46)
steht die fachliche Bestätigung der Stichtagsbewertung aus. Der technische
Test erteilt keine fachliche Freigabe. Private Originale, Kontoangaben,
lokale Pfade und echte Prüfberichte verbleiben in der Betriebsumgebung.
