# Marktpreise für das Portfolio

[Aufgabe #41](https://github.com/zonfacter/steuerreport-v2-plan/issues/41) · [API-Verträge](API_CONTRACTS_V2.md#tagesabruf-und-verlauf-der-marktbeobachtungen)

## Bedienung

1. Im Portfolio unter **Preise** den Abschnitt **Tagesabruf und Kursverlauf** öffnen.
   Das Lesen löst keine externe Anfrage aus. Der Zeitplan ist bei der Installation aus.
2. Für den Tagesabruf die Ortszeit, IANA-Zeitzone, Quelle und beide HTTP-Limits wählen.
   Optional bis zu 50 Kürzel angeben. Ohne Filter prüft die Anwendung bis zu 100
   positive Positionen in alphabetischer Reihenfolge. EUR entfällt.
3. **Täglich Marktkurse abrufen** einschalten, die angezeigten Ziele prüfen und
   den Abruf ausdrücklich bestätigen. Anschließend **Zeitplan aktivieren**.
   Jede Änderung am aktiven Plan erfordert eine neue Bestätigung.
4. Über **Stand neu lesen** den nächsten Termin, den letzten Auftrag und die
   bereits reservierten Anfragen prüfen. Ein laufender Auftrag lässt sich über
   **Marktpreisabruf abbrechen** beenden. Eine bereits gesendete Anfrage kann
   noch zurückkehren. Ein bestätigter Abbruch verwirft die Ergebnisse dieses
   Auftrags. Bereits reservierte Anfragen bleiben gezählt.
5. Zum Ausschalten das Häkchen entfernen und **Ohne Automatik speichern** wählen.
   Das gemeinsame Tageslimit gilt weiterhin. Ein Einzelabruf hat eine eigene
   Anbieterauswahl und aktiviert keinen Zeitplan.

## Welche Daten die Anwendung verwendet

Die Anwendung prüft positive Positionen und aktuell belegte Identitäten vor dem
Versand und vor dem Speichern. Bei jeder Anzeige prüft sie die Zuordnung erneut.
Veraltete oder widersprüchliche Zuordnungen bleiben ausgeblendet. Tagesabrufe
brauchen einen Originalbeleg für das Netzwerk eines nativen Coins oder die
konkrete Token-Adresse. Ein bloßes Börsenkürzel genügt dafür nicht.

- DefiLlama erhält öffentliche Preis-IDs oder belegte Token-Adressen. Beim
  manuellen Abruf bleiben die mitgelieferten öffentlichen Zuordnungen verfügbar,
  sofern die Identitätsprüfung keinen Konflikt meldet.
- [CoinGecko Simple Price](https://docs.coingecko.com/demo/reference/simple-price)
  erhält nur eine belegte native ID für BTC, ETH, SOL, BCH oder DOGE. Die Anwendung
  fragt den öffentlichen Zugang ohne Schlüssel an. Ein Tarif, die IP-Adresse oder
  [Anbieterlimits](https://docs.coingecko.com/docs/errors-and-rate-limits)
  können den Zugang beschränken. Bei Ablehnung erfolgt kein automatischer Wechsel.
- Frankfurter erhält den Zeitraum und das Währungspaar USD/EUR. Die Referenzrate
  stammt vom Kursdatum oder dem jüngsten belegten Tag bis zu sieben Kalendertage
  davor. Die Ansicht zeigt den tatsächlichen FX-Tag und den Kurs je USD.

Die Abrufe übertragen weder Wallet- und Kontodaten noch Mengen oder Zugangsdaten.
Die angefragten Preis-IDs lassen Rückschlüsse auf die Auswahl zu. Der Verlauf
enthält USD-Kurs, EUR-Kurs, Quelle, Anbieter-ID, Anbieterzeit, Abrufzeit,
FX-Nachweis und Auslöser. Fehlende, mehr als 72 Stunden alte oder in der Zukunft
liegende Anbieterzeiten erzeugen keinen neuen Messpunkt. Pro Quelle und UTC-Tag
bleibt der jüngste echte Messpunkt erhalten. Verpasste Tage bleiben leer.

Der Verlauf ist eine Portfolioansicht. Die Finanz-DuckDB wird nur lesend geöffnet.
Steuerliche Transaktionspreise, FIFO, Abschlussstände, Exporte und Archivbelege
bleiben unverändert.

## Betrieb und Grenzen

- Der reguläre ASGI-Dienst prüft den Plan alle 15 Sekunden, auch ohne geöffneten
  Browser. Nur ein zukünftiger Termin am jeweiligen Ortstag ist gültig. Nach
  15 Minuten verfällt das Zeitfenster. Eine doppelte Herbststunde nutzt das
  erste Vorkommen, eine fehlende Frühjahrsstunde verschiebt sich um die Zeitlücke.
- Je Tageslauf sind 2 bis 12 HTTP-Anfragen vorgesehen, je Einzelabruf 1 bis 12.
  Bis zu 25 Positionen bilden eine Gruppe. Der reguläre Abruf braucht je Gruppe
  eine Marktpreis- und eine FX-Anfrage. Wiederholungen und Fehler verbrauchen
  Budget. Ein zu knappes Budget liefert einen Teilstatus. Zusätzlich gelten die
  gemeinsamen Anbieterlimits für Durchsatz, Parallelität und Wiederholungen.
- Das gemeinsame Tageslimit von 1 bis 60 Anfragen gilt für beide Marktanbieter,
  FX und beide Auslöser ab 00:00 UTC. Eine Planänderung setzt den Zähler nicht
  zurück. Jede Reservierung wird vor dem Versand dauerhaft gespeichert.
- Die private Ablage unter `STEUERREPORT_STATE_DIR/market-observations/` enthält
  höchstens 90 Messtage je Reihe und insgesamt 4.096 Messpunkte. Das
  Auftragsjournal bewahrt bis zu 256 Auftragskennungen für sieben Tage auf.
  Derselbe Auftrag löst in diesem Zeitraum keinen erneuten Versand aus.
  Die Zustandsdatei ist auf 4 MiB begrenzt. Sind die Grenzen erreicht, können
  neue Reihen oder Aufträge ausbleiben. Die Oberfläche meldet die Einschränkung.
- Die Anwendung setzt ein privates lokales Linux-Dateisystem mit `flock`, atomarem
  Dateiaustausch und `fsync` voraus. Für diese Installation ist ein einzelner
  Host vorgesehen. Die Marktpreisdateien liegen mit privaten Rechten vor.
  Dateirechte bieten keine Verschlüsselung.

### Vor Nutzung von CoinGecko

Die [API-Bedingungen von CoinGecko](https://www.coingecko.com/en/api_terms)
enthalten in den Abschnitten 6 und 7 Vorgaben und Empfehlungen zu Speicherung,
Aktualisierung, Verschlüsselung, Löschung sowie zur Bereitstellung für Dritte.
Vor Aktivierung Nutzungsumfang und Rechte für den lokalen Verlauf prüfen,
das Volume verschlüsseln und gegebenenfalls die Löschung einschließlich
Sicherungen organisatorisch sicherstellen. Die Anwendung kann eine Aktualisierung
innerhalb von 24 Stunden bei Ausfällen und Zeitumstellungen nicht garantieren.
Die [Quellenangabe](https://brand.coingecko.com/resources/attribution-guide) ist
im Verlauf sichtbar. Vor einem öffentlichen Angebot sind Lizenz, Nutzungsbedingungen
und Datenschutz der konkreten Installation gesondert zu prüfen.

## Neustart und Wiederherstellung

Der Dienst reserviert den Ortstag vor der ersten Anfrage. Ein abgebrochener
oder unterbrochener Lauf startet am selben Tag nicht erneut. Bei einer
rückwärts gestellten Uhr pausieren die Abrufe, bis die Zeit aufgeholt ist.

Für eine Sicherung den Dienst stoppen und das gesamte private Volume samt
`market-observations/` und `market-observations.guard` konsistent sichern.
Die Prüfdatei bindet Generation und Zähler an den Datenbankpfad und die
Identität der langlebigen Sperrdatei. Eine abweichende oder unvollständige
Kopie pausiert geplante und neue manuelle Abrufe. Nach Prüfung des Bestands
und Stilllegung der alten Instanz den wiederhergestellten Stand in der
Oberfläche bestätigen. Das Budget bleibt bis zum nächsten UTC-Tag ausgeschöpft.
Bei einer unlesbaren Datei zuerst die konsistente Sicherung wiederherstellen.

Eine vollständige Rücksetzung der VM einschließlich aller Dateimetadaten,
Uhr und Prüfdatei kann die Anwendung ohne externes Referenzsystem nicht sicher
erkennen. Kopien deshalb zunächst ohne ausgehenden Netzwerkzugriff starten.
Mehrere geklonte Instanzen dürfen das Anbieterbudget nicht parallel nutzen.

## Isolierte Prüfung

Die Tests verwenden eine kontrollierte Uhr, synthetische Buchungen und lokale
Anbieterattrappen. Sie prüfen unter anderem die unveränderten Finanzdaten,
Neustart ohne Nutzerzugriff, Rücksicherung und Abbruch. Der Browserlauf benötigt
einen aktuellen Frontend-Build und Playwright mit Chromium.

```sh
python -m pytest -q tests/unit/test_market_observations.py tests/unit/test_market_schedule.py
python scripts/check_market_schedule_v2.py
```

Der Docker-Workflow führt im isolierten Prüfcontainer mit `--network none`
zusätzlich `python - --docker < scripts/check_market_schedule_v2.py` aus.
Der Test startet die reguläre Anwendung mit dem ASGI-Lebenszyklus und eigener
temporärer Ablage am Loopback. Er verwendet weder die laufende Betriebsdatenbank
noch externe Anbieter.
