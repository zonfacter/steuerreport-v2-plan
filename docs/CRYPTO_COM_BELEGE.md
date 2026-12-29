# Crypto.com-Detailbelege für einen MXC/BTC-Tausch

Die Regel `crypto-com-erc20-btc-v1` verbindet eine Pionex-Auszahlung von historischem MXC auf Ethereum mit einer Crypto.com-Einzahlung, einem Tausch in BTC und einer BTC-Gutschrift im Binance-Spotkonto. Sie ersetzt ein bereits vorhandenes, vorläufig in EUR bewertetes BTC-Einzahlungslos. Die Regel läuft lokal ohne externen Abruf und ohne KI. Ein allgemeiner CSV-Export oder ein Foto allein genügt dafür nicht.

## Vor der Prüfung

Arbeiten Sie mit einer geschlossenen, gesicherten Kopie des vollständigen Betriebsbestands. Verwenden Sie dieselbe private Konfiguration wie beim späteren Steuerlauf. Halten Sie das Belegverzeichnis außerhalb von Git und öffentlich ausgelieferten Ordnern. Sichern Sie es mit den übrigen privaten Belegen.

In der Datenbank müssen vier Originalzeilen vorhanden sein. Die Dateihashes der beiden Binance-Exporte bestätigen, welche Dateien zu demselben Konto gehören. Die erste Version unterstützt die älteren Dateiimporte ohne API-Kontobindung.

| Quelle | Erforderlicher Nachweis |
| --- | --- |
| Pionex | Auszahlung mit Ethereum-TXID, UTC-Zeit und gleichartiger Gebühr im Bruttobetrag |
| Binance Deposit History | Abgeschlossene BTC-Einzahlung mit Netzwerk, Zieladresse, TXID und Zeitangabe samt Dateioffset |
| Binance Transaction History | Genau ein Spot-Eintrag der Art `Deposit` mit identischer Gutschrift im Zeitfenster von zwei Minuten und ausgewiesenem Benutzer |
| Früheres Ersatzlos | Datei mit Präfix `btc_opening_deposit_lots_`, Konto `binance`, BTC-Einzahlung mit positivem EUR-Gegenwert und der BTC-TXID in `source_ref` |

Prüfen Sie vor der Bestätigung, dass es sich um eigene Konten handelt. Gleich hohe Beträge auf verschiedenen Konten sind kein Nachweis. Die Regel setzt voraus, dass die gesamte BTC-Gutschrift aus dem Tausch für diese Auszahlung einschließlich Gebühr verwendet wurde.

## Lokales Belegpaket

| Datei | Inhalt |
| --- | --- |
| `deposit.jpg`, `swap.jpg`, `withdrawal.jpg` | Drei unterschiedliche, vollständig abgewickelte Detailbelege. Kontrollieren Sie die Transkription visuell. |
| `receipt.json` | Angaben aus den Belegen, Berlin- oder anderer zutreffender Zeitversatz, Dateihashes und lokaler Kontoname. |
| `eth.json` | Objekt mit `log` aus dem ERC-20-Transfer und `block` mit `hash`, `number` und `timestamp` in der Ethereum-RPC-Darstellung. |
| `tx.json` | Bestätigte Bitcoin-Transaktion im Esplora-Format mit `txid`, `status.block_time` und `vout` in Satoshi. Die Sammelgebühr der Blockchain ist kein weiterer Abgang des Kunden. |
| `MXC_USD.json`, `BTC_EUR.json` | Unveränderte Antworten der Crypto.com Exchange für `public/get-candlestick` im Intervall `1m` einschließlich der benötigten Minuten. |
| `ecb.csv` | EZB-Reihe `EXR.D.USD.EUR.SP00.A`, gültiger Tageswert in USD je EUR am UTC-Tag der Bewertung. |

`receipt.json` verwendet Dezimalzeichenfolgen mit Punkt und Zeitangaben mit explizitem UTC-Versatz. Alle Hashfelder enthalten die 64 kleinen Hexadezimalzeichen des SHA-256-Werts der unveränderten Datei, ohne Präfix und ohne Blattkennung. Das folgende Beispiel enthält erfundene Werte und Platzhalter.

```json
{
  "format": "crypto-com-erc20-btc-v1",
  "account": "demo",
  "token": "MXC",
  "deposit_at": "2022-08-08T11:10:30+02:00",
  "deposited": "81.5",
  "deposit_from": "<ERC-20-Absender>",
  "swap_at": "2022-08-08T11:12:34+02:00",
  "spent": "81",
  "received_btc": "0.004",
  "withdrawal_at": "2022-08-08T11:17:23+02:00",
  "sent_btc": "0.0039",
  "fee_btc": "0.0001",
  "total_btc": "0.004",
  "destination": "<BTC-Ziel>",
  "deposit_image": "<SHA-256 deposit.jpg>",
  "swap_image": "<SHA-256 swap.jpg>",
  "withdrawal_image": "<SHA-256 withdrawal.jpg>",
  "binance_deposit_file": "<SHA-256 Einzahlungsdatei>",
  "binance_statement_file": "<SHA-256 Kontohistorie>"
}
```

Der [synthetische Test](../tests/unit/test_cryptocom_receipts.py) zeigt die erforderlichen Felder beider Blockchain-Auszüge. Ein Hash belegt die Unverändertheit seit der Prüfung. Die Echtheit und die richtige Lesart der Originaldateien sind gesondert zu prüfen.

## Vorschau und Berechnung

Führen Sie das Modul in der installierten Python-Umgebung aus. In Docker müssen die Kopie und das private Belegverzeichnis verfügbar sein. Der erste Aufruf liest den Bestand. Prüfen Sie vor dem zweiten Aufruf die Beträge, das Ersatzlos, die Zeitpunkte und die Kursquellen. Verwenden Sie den ausgegebenen Wert von `preview_sha256`.

```sh
python -m steuerreport_v2.importers.cryptocom_cli \
  --database /state/data/kopie.duckdb --evidence /belege

python -m steuerreport_v2.importers.cryptocom_cli \
  --database /state/data/kopie.duckdb --evidence /belege \
  --apply "$PRUEFWERT" --output /state/data/geprueft.duckdb
```

Die Ausgabe muss neu sein und im selben Datenverzeichnis liegen. Bei geänderten Dateien, uneindeutigen Treffern oder fehlenden Quelllosen wird keine neue Datenbank veröffentlicht. Die Quelldatei bleibt bestehen. Ein identisches Paket wird als bereits importiert erkannt. Das Modul überschreibt keine aktive Installation und bestätigt keine Steuererklärung.

## Zuordnung in der Oberfläche nachvollziehen

Öffnen Sie unter **Transaktionen** die Buchung und wählen Sie **Steuerzuordnung**. Im Abschnitt **Historischer EUR-Kursnachweis** lassen sich die beiden Tauschseiten einzeln aufklappen. Die Auszahlungen zeigen die Gebühren jeweils beim Quellkonto. Vergleichen Sie die Prüfsummen im Kursnachweis mit den unveränderten Dateien des privaten Belegpakets. Beim MXC-Kurs gehört der zweite Wert zur EZB-Datei.

„Kontoauszug abgeglichen“ und „Ersatzlos abgelöst“ bezeichnen die beiden erhaltenen Belege zur selben Binance-Gutschrift. Die Gutschrift erscheint mit der tatsächlichen Menge im Spotkonto. Beide Belege haben die Menge null. Der interne Ereignistyp dieser Zeilen bleibt für bestehende Exporte erhalten.

## Prüfergebnis verstehen

- Die Altdateien bleiben erhalten. Die belegte Binance-Einzahlung trägt die Gutschrift im Spotkonto. Der parallele Kontoauszug und das vorläufige Los bleiben Belegzeilen ohne Saldo- oder Steuerwirkung.
- Das Netto der Pionex-Auszahlung trägt die ursprünglichen FIFO-Lose zum Tausch. Die Gebühr verbraucht getrennt Einheiten am Quellkonto. Die BTC-Gebühr geht aus dem erworbenen Los ab. Nur der versandte Rest geht auf Binance über.
- Die Regel bewertet den Erlös mit den erhaltenen BTC und die BTC-Anschaffung mit dem abgegebenen MXC. Sie verwendet den Schluss der unmittelbar zuvor vollständig beendeten Handelsminute mit positivem Volumen. Die USD-Umrechnung nutzt den Tagesreferenzkurs der EZB. Diese Marktwerte können vom Ausführungskurs abweichen. Die Kursdaten gelten nur für die zugehörigen Buchungen.
- Die beiden Auszahlungsgebühren sind hier Entgelte für Transfers in Kryptowerten. Die Regel bewertet sie jeweils als eigene Leistung zum Marktwert. Sie zieht sie nicht zusätzlich als Handelskosten ab. Ein anderer wirtschaftlicher Zusammenhang erfordert eine eigene fachliche Prüfung. Grundlage sind [BMF-Schreiben vom 6. März 2025, Rn. 58 bis 60](https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Einkommensteuer/2025-03-06-einzelfragen-kryptowerte-bmf-schreiben.pdf?__blob=publicationFile&v=2#page=20).
- Die restlichen MXC bleiben beim jeweiligen Konto. Für eine spätere Tokenmigration wird ein eigener Nachweis benötigt. Bei einer erneuten Normalisierung bleiben die Zuordnungen bestehen. Soll die Zuordnung zurückgenommen werden, ist zuerst das verknüpfte Belegpaket aus einer gesicherten Kopie zu entfernen und der Bestand neu zu berechnen.
