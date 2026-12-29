# Steuerreport V2 0.2.0rc61

## Deutsch

### Crypto.com und die BTC-Gutschrift

Die [Importregel](CRYPTO_COM_BELEGE.md) führt eine Pionex-Auszahlung von historischem ERC-20-MXC, den Tausch auf Crypto.com und die Binance-Gutschrift zusammen. Sie prüft die Belege bei der Übernahme erneut und bewahrt die FIFO-Historie. Bei einem identischen Reimport zählt die Gutschrift weiterhin einmal.

Seit [rc60](RELEASE_0.2.0rc60.md) erklärt die Oberfläche die zugehörigen Belegzeilen. Unter **Transaktionen** kennzeichnet „Kontoauszug abgeglichen“ die zweite Ansicht der Einzahlung. „Ersatzlos abgelöst“ kennzeichnet den früheren vorläufigen EUR-Wert. Beide Zeilen bleiben als Belege erhalten. Der Bestand ändert sich nur durch die wirtschaftlichen Buchungen.

Unter **Details → Steuerzuordnung → Historischer EUR-Kursnachweis** zeigen die Auszahlungen die separat bewerteten Gebühren. Der Tausch zeigt die Marktwerte für Erlös und Anschaffung getrennt. Die angezeigten SHA-256-Prüfsummen lassen sich mit der lokalen Kursdatei und gegebenenfalls dem EZB-Beleg vergleichen. Private Dateien bleiben im Belegpaket.

### Einsatz und Grenzen

Der Docker-Workflow kennzeichnet die isolierten Testcontainer vor der Veröffentlichung und nach dem Download. Der Test verwendet in beiden Fällen ein leeres, anonymes Datenvolume ohne Netzwerkzugriff.

Diese Fassung ändert die Darstellung. Die Berechnung aus rc60 bleibt gleich. Wer bereits rc60 verwendet, muss dieselben Belege für diese Anzeige nicht erneut importieren. Die Regel deckt den dokumentierten historischen Transferweg ab. Eine spätere Tokenmigration braucht einen eigenen Nachweis. Die Software erteilt keine fachliche Freigabe. Vor dem Update Datenvolume, Konfiguration und Vault-Schlüssel gemeinsam sichern.

## English

### Crypto.com and the BTC deposit

The [import rule](CRYPTO_COM_BELEGE.md) connects a Pionex withdrawal of legacy ERC-20 MXC, a trade on Crypto.com and the corresponding Binance deposit. It rechecks the evidence when applying the import and preserves FIFO history. Reimporting the same evidence leaves one economic credit.

This update to [rc60](RELEASE_0.2.0rc60.md) explains the supporting records. In the German interface, “Kontoauszug abgeglichen” identifies a matching account statement. “Ersatzlos abgelöst” identifies the superseded opening lot. Both remain available for review without adding to the balance.

Open **Transaktionen → Details → Steuerzuordnung → Historischer EUR-Kursnachweis** to see how the two withdrawal fees were valued. The swap shows separate market values for proceeds and acquisition cost. Compare the SHA-256 digests with the local price file and, where applicable, the ECB record. Private files stay in the local evidence bundle.

### Scope and upgrade

The Docker workflow labels the isolated test containers before publication and after a fresh image pull. Each test uses an empty anonymous volume with networking disabled.

The calculation is unchanged from rc60. Existing rc60 users can use the updated display without reimporting the same receipts. The rule covers the documented historical route. Later token migrations require separate evidence. A successful export does not constitute professional tax approval. Back up the data volume, configuration and vault key together before upgrading.

## Docker

`ghcr.io/zonfacter/steuerreport-v2:0.2.0rc61`

[Änderungen seit rc60 / Changes since rc60](https://github.com/zonfacter/steuerreport-v2-plan/compare/v0.2.0rc60...v0.2.0rc61)
