# Altdaten und Docker abgleichen

## Aktueller Zugriff am 29.11.2026

Vom Arbeitsrechner liefen die TCP-Verbindungen zu `legacy-host.example.invalid` auf
8000 (bisherige Oberfläche), 8010 (dokumentierter V2-Altdienst) und
18010 (Docker) in ein Zeitlimit. Auch 18014 antwortete nicht. Die
Navigation zum Docker-Dashboard im Browser lief ebenfalls in ein
Zeitlimit. Im Arbeitsverzeichnis lagen keine Datenbanksicherungen beider
Stände vor. Der aktuelle Vergleich der Finanzdaten ist daher offen.

## Vorhandener Vergleich echter Daten

Der lesende Lauf vom 28.10.2026, 17:37 bis 17:42 UTC, verglich eine damals
bestätigte V1-Datei, eine V2-Altdaten-Kandidatendatei und die damals dem
Docker-Volume bestätigte Datenbank. Die aktive Zuordnung der V2-Kandidatendatei
zum Dienst 8010 blieb offen.

| Metrik am 28.10.2026 | V1 | V2-Altdatenkandidat | Docker 18010 |
| --- | ---: | ---: | ---: |
| Rohobjekt-Projektionen | 55.170 | 49.483 | 4.088 |
| Import-Batches im V2-Schema | — | 45 | 1 |
| Canonical Events im V2-Schema | — | 50.074 | 3.214 |
| Preiszeilen im V2-EUR-Ledger | — | 17.011 | 457 |
| FIFO-Lots im V2-Schema | — | 40.949 | 0 |
| Steuerzeilen in der gemeinsamen Projektion | 783.772 | 50.978 | 0 |
| Abgabesnapshots im V2-Schema | — | 1 | 0 |

V1 enthält bei den Steuerzeilen alle historischen Jobs. Die Zahlen sind
deshalb kein Vergleich je Steuerjahr oder nach identischer Methode. Die
Rohprojektionen fanden jeweils null byteinhaltlich beziehungsweise semantisch
identische Vollobjekte im untersuchten Vergleichsformat. Unterschiedliche
Serialisierung und verschiedene Datenmodelle können denselben wirtschaftlichen
Vorgang unterschiedlich darstellen. Der Lauf belegt unterschiedliche
Rechengrundlagen für die gelesenen Stände. Aus seinem Ergebnis lässt sich kein
Datenverlust oder Fehler in der Steuerformel ableiten.

Die Zeilenzahlen stammen aus der abschließenden
[Ergebnisdatei](2026-10-28/blocker-closure/parity-summary.json).
Prüfgrenzen und Reproduktion dokumentiert der
[Originalbericht](2026-10-28/blocker-closure/LEGACY_PARITAET.md).

## Vergleich sobald Daten verfügbar sind

Für neue belastbare Aussagen werden der aktive Altstand und der aktive
Docker-Datenstand oder jeweils eine konsistente Sicherung mit Erstellungszeit
benötigt. Zuerst Datenumfang, Methodenstand und Berichtsjahre zuordnen. Dann
je Quelle und Jahr Rohdaten, Ereignisse, Mengen, Reviews und Kursabdeckung
bewerten. Bei gebundenen gemeinsamen Ereignissen Erlös, Anschaffungskosten,
Gebühren, Gewinn/Verlust und den verwendeten Kurs getrennt vergleichen.
Unzuordenbare Datensätze, fehlende Preisbelege und fehlende Archive separat
ausweisen. Das Ergebnis darf keine privaten Transaktionszeilen, Kontonamen oder
Schlüssel ins Repository übernehmen.
