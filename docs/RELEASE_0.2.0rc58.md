# Steuerreport V2 0.2.0rc58

- Die Marktansicht prüft Börsenprodukte aus Originalen von Binance, Binance Simple Earn, Bitget und Pionex. Sie zeigt die Quellen, die Regelversion und die Marktkennung an.
- Bei unvollständigen Belegen, unklarer Migration, abweichenden Verträgen oder Spamverdacht bleibt der automatische Abruf für die betroffene Position aus.
- Die Zuordnung gilt nur für die Marktansicht. Sie ändert keine Importdaten, historischen Preise, FIFO-Lose oder Steuerberechnungen.

## Nachweis und Erweiterung

Die Regel `exchange-products/1` in `domain/market_exchange_products.py` unterscheidet den Produktcode der Börse von einem konkreten Netzwerk. Sie rekonstruiert aus den Belegen die Ereignisse und vergleicht Rohobjekt, Konto, Schlüssel, UTC-Zeit, Beträge sowie Haupt-, Gegen- und Gebührenrolle mit dem aktuellen Import. Bei einem Bitget-Transfer genügt ein USDT-Gegenwert allein nicht. Eine Binance-Gegenbuchung aus Auto-Invest benötigt eine ausgeglichene Gruppe belegter Käufe. Der Abruf verwendet ausschließlich die im Projekt hinterlegten Marktkennungen. Ein Vertrag aus einer Wallet muss zusätzlich zum Produkt passen. MXC bleibt bei Pionex ohne belegte Migration offen.

Für eine Erweiterung sind die Produktkennung unter `PRODUCTS`, die Quellenprüfung unter `_PARSERS` und bei Token mit Vertragsnachweis die Bindung unter `_MINTS` zu prüfen. Zeitraum, Umbenennungen und Gegenbeispiele mit gleichlautenden Kürzeln in den Tests ergänzen. Einträge im Preiskatalog allein reichen nicht. Bei einer Änderung der fachlichen Regeln die Regelversion erhöhen.

Öffentliche Referenzen für den Katalog

- [Binance-Produktverzeichnis](https://www.binance.com/bapi/asset/v2/public/asset/asset/get-all-asset) und [Handelsende HNT](https://www.binance.com/en/support/announcement/detail/f1a8aa29692b4442a8f18be2076e14a0)
- [Bitget-Produktkennungen und Netzwerke](https://api.bitget.com/api/v2/spot/public/coins)
- [Pionex-Coinliste](https://www.pionex.com/en/coinlist) und [Marktpaare bei CoinGecko](https://api.coingecko.com/api/v3/exchanges/pionex/tickers)
- [CoinGecko-IDs und Verträge](https://api.coingecko.com/api/v3/coins/list?include_platform=true) und [MXC-Migration](https://www.coingecko.com/en/coins/moonchain)

## Prüfung

Mit `python -m pytest tests/unit/test_market_exchange_products.py tests/unit/test_market_exchange_columns.py tests/unit/test_market_deposit_identity.py` lassen sich Zuordnung, Konflikte, erneuter Import und Wiederherstellung mit synthetischen Daten prüfen. Der Lesezugriff auf `/api/v1/prices/market-observations` zeigt unter `exchange_products` die aktuell belegten Produkte für die im Kursjournal geprüften Positionen. Ein bestätigtes Produkt garantiert keinen verfügbaren Kurs.
