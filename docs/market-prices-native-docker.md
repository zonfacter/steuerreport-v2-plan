# Marktpreise im nativen Bestand und in Docker

Stand 14.12.2026 · [Identität #40](https://github.com/zonfacter/steuerreport-v2-plan/issues/40) · [Quellen #42](https://github.com/zonfacter/steuerreport-v2-plan/issues/42) · [V1-Cache #44](https://github.com/zonfacter/steuerreport-v2-plan/issues/44)

## Welche Funktion passt zur Aufgabe?

* **Historische Buchung bewerten.** Unter **Portfolio & Haltefristen** den
  [historischen Preisbedarf](HISTORISCHE_EUR_PREISE.md) planen. Ein Abruf
  benötigt die Zustimmung zum HTTP-Budget. Die Preisvorschau zeigt die
  Auswirkung auf einer Kopie. Erst die getrennte Bestätigung der Preise
  und der Neuberechnung ändert die aktive Berechnung.
* **Vorhandenen V1-Beleg verwenden.** Für einen offenen Tag lassen sich
  zwei archivierte Originaldateien mit der V1-Preisdatenbank vergleichen.
  Dieser Weg braucht keinen externen Abruf. Die Anleitung folgt unten.
* **Heutigen Bestand beobachten.** Der manuelle Abruf und die
  [optionale Tagesplanung](MARKTPREISE_TAGESABRUF.md) verwenden eine eigene
  Ablage unter `STEUERREPORT_STATE_DIR/market-observations`. Das ist kein
  Nachweis des Ausführungskurses einer früheren Buchung.
* **Ältere Direktimporte.** `/api/v1/prices/backfill/current-portfolio` und
  der historische Direktabruf können ins gemeinsame Preisledger schreiben
  und die Pipeline starten. Vorher die [Grenzen der Direktimporte](https://github.com/zonfacter/steuerreport-v2-plan/blob/main/docs/ISSUE_44_FX_BACKFILL_GRENZEN.md)
  lesen. Sie unterscheiden sich von der getrennten Marktbeobachtung und
  der historischen Belegvorschau.

## Quellen und Zugangsgrenzen

Die native Spalte beschreibt die Altinstallation laut Bestandsaufnahme vom
30.10.2026. Einzelne Skripte und Zugänge hängen vom jeweiligen Altstand ab.
Im V1-Quellstand lassen sich der CoinGecko-/DefiLlama-Backfill unter
`scripts/crypto_price_backfill_usd.py` und der Frankfurter-Einzeltag unter
`src/tax_engine/fx/service.py` unabhängig davon nachvollziehen. Ein Eintrag
in `configs/crypto_price_sources.json` belegt lediglich eine Konfiguration.

| Quelle | Nativer Ablauf | V2 in Docker | Was vor dem Einsatz zu prüfen ist |
| --- | --- | --- | --- |
| Yahoo Finance | Chart-Tagesclose in USD über `src/tax_engine/fx/yahoo_prices.py` und `scripts/yahoo_price_backfill_usd.py` im inventarisierten Altstand | Lokale Chart-Originale plus V1-Cache und FX-Original für die unten genannten fünf nativen Assets. Kein Live-Connector. | [Yahoo-Nutzungsbedingungen](https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html) und Rechte an den konkreten Daten prüfen. Der Altcode belegt weder einen offiziell freigegebenen Chart-Zugang noch dauerhafte Kostenfreiheit oder Weitergaberechte. |
| CoinGecko | Historischer USD-Preis je Coin-ID und Tag | Die historische Vorschau prüft die Antwort-ID und liest EUR direkt. Datum in `YYYY-MM-DD`. Die [Historie](https://docs.coingecko.com/reference/coins-id-history) liefert eine UTC-Tagesreferenz. | Tarif, Historientiefe, [Anfragelimits](https://docs.coingecko.com/docs/errors-and-rate-limits) und [API-Bedingungen](https://www.coingecko.com/en/api_terms) prüfen. |
| DefiLlama | USD-Historie über eine `coingecko:`-Referenz | Die Vorschau verwendet die geprüfte ID oder den konkreten Token, den gelieferten Zeitstempel und einen gesonderten USD/EUR-Beleg. | Die [Dokumentation](https://api-docs.defillama.com/llms-free.txt) trennt den limitierten freien Host vom Pro-Zugang. Der freie Host garantiert keine vollständige Historie. |
| Frankfurter | USD/EUR-Einzeltag oder archivierte Zeitreihe mit Quelltag | Die V1-Prüfung liest lokale v1-Originale. Die externe historische Vorschau fragt v2 mit EZB als Provider ab. Beide Wege halten den tatsächlichen FX-Quelltag fest. | [Dienst und Datenquellen](https://frankfurter.dev/) prüfen. Eine Tagesreferenz belegt keine intratägige Veröffentlichungszeit. |
| CoinMarketCap | Weiterer historischer Backfill im Altbestand | ID in der Konfiguration. Kein eigener historischer V2-Connector oder automatischer V1-Originalimport für diese Quelle. | [Tarif, Historientiefe und Nutzungsart](https://coinmarketcap.com/api/pricing/) hängen vom gewählten Plan ab. |
| OHLCV-CSV | Import von Kerzendaten aus Dateien | Kein allgemeiner Parser für fremde OHLCV-Dateien. Der V2-Preis-CSV erwartet bereits belegte EUR-Preise und kann direkt neu rechnen. | Quelldatei, Zeitzone, Kerzenintervall, Schlusskurs, Währung und Nutzungsrechte des konkreten Datenlieferanten klären. |
| Solana und Jupiter | Aktuelle Solana-Bestandsansicht mit Jupiter und SOL-Ersatzabfrage über CoinGecko | Die Historienvorschau prüft originale Mint-Adressen oder den nativen Netzwerkbeleg. Kein aktueller Jupiter-Preis als Ersatz für historische Kurse. | Die [Jupiter Price API](https://developers.jup.ag/docs/price) liefert aktuelle USD-Kurse. Eine Mint-Adresse oder ein RPC-Kontostand allein belegt keinen EUR-Kurs. |

Für die Marktbeobachtung kann CoinGecko als eigene USD-Quelle für
belegte native IDs gewählt werden. Dieser Weg prüft `last_updated_at`
und verwendet Frankfurter für die Umrechnung. Er ist keine automatische
Ersatzquelle für fehlende historische Daten.

Die Anbieterbelege der Vorschau trennen Anfrage, Abrufzeit und Kurszeit.
Ein Tageswert kann erst später abgerufen worden sein. Das System übernimmt
keine heutige Beobachtung als fehlenden historischen Preis. Ein lesbares
Archiv beweist weder den ursprünglichen Netzabruf noch die Berechtigung zur
Weitergabe. Belege privat halten. Keine Zugangsdaten, Wallet-Historien oder
Originaldateien in das öffentliche Repository aufnehmen.

## Archivierte Tageskurse ohne Netzwerk übernehmen

1. Die V1-SQLite-Datenbank dem Backend lesbar bereitstellen. Standard ist
   `reference/legacy-prices.db` unter dem Importordner. Alternativ
   `STEUERREPORT_V1_FX_DB_FILE` vor dem Backendstart auf den Pfad **im
   Container** setzen und nach einer Änderung den Dienst neu starten.
   Bei aktiver SQLite-Datenbank den konsistenten Stand einschließlich
   festgeschriebener WAL-Änderungen bereitstellen. Eine einzelne kopierte
   Hauptdatei kann jüngere Transaktionen auslassen. Freien Platz für eine
   temporäre SQLite-Kopie vorhalten.
2. **Alle erkannten Token** wählen und **Preisbedarf planen** anklicken.
   Für einen offenen nativen Kurstag **V1-Originale prüfen** wählen.
   Aktuell sind BTC auf Bitcoin, ETH auf Ethereum-Mainnet, SOL auf Solana,
   BCH auf Bitcoin Cash und DOGE auf Dogecoin unterstützt. Das Netzwerk
   muss sich für jede betroffene Haupt-, Gegen- und Gebührenrolle im
   jeweiligen Original desselben UTC-Tags nachvollziehen lassen.
3. Yahoo-Chart und Frankfurter-JSON unverändert auswählen, je höchstens
   2 MiB. **Originale mit V1 abgleichen** prüft unter anderem Ticker,
   abgeschlossene Tagesperiode, USD-Schlusskurs, FX-Quelltag und EUR je
   USD. Die Dateiprüfsummen sind einsehbar. Ein Dateitausch verwirft den
   Abgleich. Der Vergleich allein speichert keinen Preis.
4. **Isolierte V1-Kursvorschau erstellen** prüft zusätzlich die Herkunft der
   Buchungen. Die Anwendung archiviert beide Originale getrennt und zeigt
   die Auswirkung des Preises. Für die Übernahme die freigebende Person
   angeben sowie Preise und Neuberechnung ausdrücklich bestätigen.
5. Ändert sich die V1-Datenbank, die Zuordnung, der V2-Bedarf, der
   vorbereitete Rechenstand oder eine Belegdatei, die Daten erneut prüfen.
   Dieselbe bestätigte Vorschau erzeugt keinen zweiten Preis oder Steuerlauf.
   Abgeschlossene Jahresarchive bleiben erhalten.

Ein fehlender Börsen-Netzwerkbeleg, zwei gleichnamige Contracts, ein
widersprüchlicher Mint oder eine mehrfach vergebene Anbieter-ID können
die Auswahl verhindern. Der Prüfstatus und der Grund stehen im Preisplan.
Netzwerk und Contract aus dem Original klären. Eine manuelle Mappingzeile
beseitigt keinen Widerspruch. Andere Token, fehlende Originale und
unbelegte Zeitpunkte bleiben offen. Die Übernahme belegt weder einen
Ausführungskurs noch die Stichtagszulassung aus
[#46](https://github.com/zonfacter/steuerreport-v2-plan/issues/46).

## Reproduzierbare Prüfung ohne Anbieterzugriff

Im eingerichteten Entwicklungsstand mit lokal gebautem Frontend und
installiertem Chromium aus dem Projektordner ausführen. Die Tests erzeugen
eigene Datenbanken und synthetische Antworten.

```bash
python -m pytest -q tests/unit/test_v1_fx_cache_original_evidence.py tests/unit/test_price_identity_and_original_guards.py tests/unit/test_current_portfolio_asset_identity.py tests/unit/test_token_identity_conversion.py
python scripts/check_historical_prices_browser_v2.py --output /tmp/steuerreport-historische-preise
```

Der Browserfall vergleicht 100 USD je BTC am 01.01.2024 mit 0,90 EUR je
USD vom 29.12.2023. Erwartet werden 90 EUR je BTC, zwei getrennte Belege,
kein Anbieterabruf, keine Änderung der V1-Datei und unveränderte
Rohbuchungen. Die Backendtests prüfen unter anderem abweichende Originale,
Zeitreihengrenzen, verworfene Vorschauen und Wiederholungen. Sie geben
weder einen Live-Tarif noch eine konkrete private Installation frei.

## Älteres CoinGecko-Skript

`scripts/backfill_coingecko_prices_v2.py` öffnet die vorhandene Datenbank
lesend. Es initialisiert und migriert kein Schema. `--execute` bleibt vor
Datenbank- und Netzwerkzugriff gesperrt. Die historische Antwort muss die
angefragte Coin-ID tragen. Bei abweichender Antwort-ID startet das Skript
keine Ersatzabfrage. Eine ausdrücklich aktivierte aktuelle Ersatzabfrage
bleibt als zeitlich ungeprüfter Kandidat gekennzeichnet.
