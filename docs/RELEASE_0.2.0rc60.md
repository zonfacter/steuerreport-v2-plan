# Steuerreport V2 0.2.0rc60

[Deutsch](#deutsch) · [English](#english) · [Changelog](../CHANGELOG.md)

## Deutsch

### Was sich ändert

Der neue [lokale Belegimport](CRYPTO_COM_BELEGE.md) verarbeitet den Weg von historischem MXC auf Ethereum über Crypto.com zu einem Binance-Spotkonto. Er führt die Pionex-Auszahlung, die drei Crypto.com-Detailbelege und die Binance-Originale zusammen. Die Vorschau zeigt Mengen, Gebühren, Zeitpunkte und Kurse. Die Übernahme liest die Originale erneut und erzeugt eine eigene berechnete Datenbankkopie.

Der Tausch erzeugt ein BTC-Los mit dem tatsächlichen Anschaffungszeitpunkt. Die nachgewiesene Einzahlung ersetzt den vorläufigen EUR-Ansatz. Der parallele Kontoauszug hat keine zweite Bestandswirkung. Beide Auszahlungsgebühren verbrauchen getrennt Einheiten aus den zugehörigen Quelllosen. Der Kursnachweis verknüpft die letzte vollständig abgeschlossene Handelsminute und bei USD-Kursen den Tagesreferenzkurs der EZB mit der konkreten Buchung. Jahresprüfung und Kursabruf berücksichtigen diesen Nachweis nur für die zugehörige Buchung.

### Seit der letzten öffentlichen Version rc47

- Die Importprüfung für Bitget, die Übernahme von Solana- und Helium-Belegen sowie die Kontrolle historischer Währungskurse wurden erweitert.
- Jahresberichte und Belegpakete berücksichtigen Änderungen an privaten Nachweisen. Die Jahresprüfung vermeidet doppelte Abfragen und lädt historische Kurse erst bei Bedarf.
- Im Dashboard lassen sich Marktpreise abrufen, fehlende Nachweise prüfen und bestätigte Börsenprodukte von offenen Zuordnungen unterscheiden. Ein Marktpreisabruf ändert keine historische Steuerbewertung.

### Prüfung und Einsatzgrenzen

Die [Regressionstests](../tests/unit/test_cryptocom_receipts.py) verwenden synthetische Daten. Sie prüfen beide FIFO-Varianten, Gebühren, die erneute Verarbeitung nach Wiederherstellung, veränderte Belege, mehrdeutige Gegenbuchungen und die Rücknahme. Die Jahresprüfung kann auch bei korrekten Buchungen weitere Nachweise verlangen.

Das Paket setzt transkribierte Detailbelege und passende Altimporte voraus. Prüfen Sie die Transkription und die Kontoeigentümerschaft. Die Regel erkennt keine spätere Tokenmigration und ersetzt keine fachliche Prüfung der Gebühren. Eine Installation allein ändert keine Nutzerdaten. Vor einer Übernahme den vollständigen [Betriebsbestand sichern](DOCKER_BACKUP_RESTORE.md) und die Ergebnisse in einer Kopie kontrollieren.

## English

### What changed

The new [offline receipt importer](CRYPTO_COM_BELEGE.md) handles legacy MXC on Ethereum routed through Crypto.com to a Binance Spot account. It reconciles the Pionex withdrawal, three Crypto.com transaction details and the Binance records. The preview shows amounts, fees, timestamps and prices. Applying it checks the original files again and produces a separate recalculated database copy.

The swap creates a BTC lot at its actual acquisition time. The verified credit replaces the provisional EUR cost basis. The second account statement has no additional balance impact. Each withdrawal fee consumes units from the corresponding source lots. Each valuation links to the last fully completed trading minute and, for USD quotes, the daily ECB reference rate. Annual checks and price requests apply this evidence only to the matching transaction.

### Since the last public version rc47

- Additional checks cover Bitget imports, the preservation of Solana and Helium evidence and historical exchange rates.
- Annual reports and evidence packages reflect changes to private evidence. Annual checks avoid duplicate requests and load historical prices on demand.
- The dashboard supports market price refreshes, missing evidence diagnostics and a view of confirmed and unresolved exchange products. Refreshing market prices leaves historical tax valuations unchanged.

### Validation and limitations

The [regression tests](../tests/unit/test_cryptocom_receipts.py) use synthetic data. They cover both FIFO modes, fees, reprocessing after restore, changed evidence, ambiguous matches and rollback. Other documentation may still be required for annual filing.

The importer requires transcribed receipts and matching legacy records. Verify the transcription and account ownership. The rule does not infer a later token migration or provide tax approval. Installing the release alone leaves user records unchanged. [Back up the full installation](DOCKER_BACKUP_RESTORE.md) and review the results in a copy before promotion.

## Docker

`ghcr.io/zonfacter/steuerreport-v2:0.2.0rc60`

[Änderungen seit rc47 / Changes since rc47](https://github.com/zonfacter/steuerreport-v2-plan/compare/v0.2.0rc47...v0.2.0rc60)
