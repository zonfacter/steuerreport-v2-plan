# Jupiter-Perpetuals offline abgleichen

Das Prüfmodul gleicht historische SOL- und BTC-Positionen eines Inhabers gegen lokal archivierte Belege ab. Es ruft keine Anbieter auf, öffnet keine Datenbank und schreibt keine Buchungen. Die steuerliche Einordnung bleibt offen.

## Ausführung

Im installierten V2-Paket mit drei lokalen UTF-8-Dateien ausführen.

```sh
python -m steuerreport_v2.domain.jupiter_perps --csv trades.csv --rpc solana.jsonl --fx usd-eur.json --zeilen
```

* **CSV** enthält den Jupiter-Export mit Kopfzeile und Kommatrennung. Erforderlich sind `Transaction ID`, `Created at`, `Asset`, `Position`, `Position change`, `Order type`, `Trade size ($)`, `Execution price ($)`, `Deposit / Withdraw ($)`, `Profit / Loss ($)`, `Trade fee ($)` und `Liquidation fee ($)`. Die ID ist die Ausführungssignatur oder ihr Solscan- bzw. Solana-Explorer-Link. Die Zeit enthält den UTC-Versatz, etwa `Sun May 05 2024 14:00:02 GMT+0200`. Maximal 5.000 Datenzeilen und 4 MB.
* **JSONL** enthält pro Zeile eine erfolgreiche Solana-`getTransaction`-Antwort in `jsonParsed` oder ihr Ergebnisobjekt einschließlich innerer Anweisungen und Salden. Benötigt werden alle zugehörigen Aufträge und Ausführungen genau einmal. Bei gekoppelten Zusatzaufträgen ohne Ausführung müssen die gesonderten Schlussbelege mitgeliefert werden. Fehlende oder widersprüchliche Belege verhindern eine Gesamtsumme. Keine fremden Transaktionen beimischen. Maximal 150 MB.
* **FX** enthält eine archivierte Frankfurter-v1-Antwort für einen Tag oder Zeitraum mit Basis USD, Betrag 1 und EUR-Kursen. Maximal 2 MB. Ein synthetisches Beispiel für das Zeitreihenformat folgt.

```json
{"amount":1,"base":"USD","rates":{"2024-05-03":{"EUR":0.9}}}
```

## Ergebnis lesen

Bei Erfolg liefert die CLI JSON und Status 0. Die SHA-256-Werte binden den Bericht an die drei Dateien. Mit `--zeilen` enthält er zusätzlich die CSV-Zeile, Hashes der Ausführungs- und Auftragssignaturen, UTC-Zeit, Beträge, FX-Referenztag und Kurs. Den Bericht vertraulich behandeln. Die Prüfung kontrolliert die Konsistenz der eingereichten Dateien. Sie verifiziert weder deren Herkunft kryptografisch noch die Vollständigkeit des gesamten Kontos.

Für den CSV-Vergleich gelten je Betrag höchstens 0,005 USD Abweichung, für Gewinn oder Verlust 0,01 USD. Gerechnet wird mit den Ereigniswerten. `netto_usd` entspricht dem Gewinn oder Verlust abzüglich Handels- und Liquidationsgebühren. Der Zahlungsfluss muss für abgeschlossene Positionen in USD aufgehen. Die beiden EUR-Summen können durch verschiedene Zahlungstage abweichen. Jedes Ereignis verwendet die jüngste verfügbare USD/EUR-Referenz am oder vor dem UTC-Tag, höchstens sieben Kalendertage alt.

Bei Widerspruch beendet die CLI die Prüfung mit Status 2 ohne Teilsumme. Nur bekannte historische Ereignisformate werden ausgewertet. Vollständige Positionsverläufe auch über Jahresgrenzen hinweg bereitstellen. Ungeklärte Reste, zeitgleiche Ereignisse derselben Position ohne belegte Reihenfolge oder separate Rückzahlungen bei Liquidation erfordern weitere Belegprüfung.

Die synthetischen Tests laufen mit `python -m pytest -q tests/unit/test_jupiter_perps.py`.
