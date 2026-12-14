# Steuerreport V2 0.2.0rc52

## Verwendung

- **Import** prüft bei Bitget USDT-M den Kontobereich und den vollständigen
  Liquidationsbeleg für beide Richtungen. Die Gebühr wird mit ihrem
  Originalvorzeichen einmal in den Saldo übernommen. Die
  [Bitget-Typenliste](https://www.bitget.com/docs/uta/enum) beschreibt die
  beiden Richtungen. Ein Steuerentscheid über Derivate folgt daraus nicht.
- **Bitget Spot** gleicht das Finanzbuch mit den Ausführungsbelegen des
  gewählten Kontos ab. Beim Kauf und Verkauf bleibt die Kurswährung des
  Handelspaars erhalten. Das [Werkzeug für ältere Importe](BITGET_SPOT_ARCHIV.md)
  erfordert eine getrennte Wiederherstellung und beide Originaldateien.
  Ein Update allein schreibt frühere Jahresstände nicht um.
- **Solana** prüft beim erneuten Einlesen, wer die Netzwerkgebühr
  tatsächlich bezahlt hat. Bei bereits bestätigten neutralen Buchungen
  bleibt der Belegbezug auch ohne die frühere lokale Zuordnungsdatei erhalten.
- **Dashboard → Ledger-Historie** zeigt ein Kalenderjahr oder die letzten
  7, 30, 90 oder 365 Tage. Fehlende und unvollständige Bewertungen sind
  gekennzeichnet. Die Bestände nennen die verwendete Mengenquelle.
- **Portfolio → Preise** bietet einen getrennten, standardmäßig deaktivierten
  [Tagesabruf](MARKTPREISE_TAGESABRUF.md). Die Bedienung prüft außerdem
  [historische Kursbelege](market-prices-native-docker.md) aus V1.
- Der [Offlinevergleich](audit/BUCHUNGEN-ALT-DOCKER-OFFLINE.md) ergänzt
  die Nachweise zur Migration. Eine fehlende Bindung des früheren
  Programmstands oder der damaligen Kurswahl bleibt ausgewiesen.

## Betrieb und Grenzen

Vor dem Update die [Sicherung mit Wiederherstellung](DOCKER_BACKUP_RESTORE.md)
prüfen. Bei Zweifeln am Stand eines wiederhergestellten Marktpreisjournals
bleibt der Tagesabruf bis zur Bestätigung aus. Alte Abgabestände behalten
ihre eigenen Belege. Ein Bericht mit offenen Fachfragen kann als Vorschau
heruntergeladen werden. Die [Stichtagsprüfung #46](https://github.com/zonfacter/steuerreport-v2-plan/issues/46)
bleibt der fachlichen Bestätigung vorbehalten.

[Produktprüfung](PRODUKTABNAHME.md) · [Changelog](../CHANGELOG.md)
