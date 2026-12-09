# Steuerreport V2 0.2.0rc45

Historische Kursvorschauen zeigen ihren Bearbeitungsstand. Eine gespeicherte
Vorschau, deren Daten- oder Softwarestand sich geändert hat, bleibt mit ihren
Belegen im Archiv. Die Oberfläche zeigt, ob die Vorschau weiterhin zur
Übernahme bereitsteht, und bietet bei einem veralteten Stand eine neue Planung
für den aktuell ermittelten Preisbedarf an. Gespeicherte Prüfsummen und
Prüfzahlen beziehen sich weiterhin auf die jeweilige Vorschau.

Die Listen- und Detailendpunkte liefern den zusätzlichen Anwendungsstatus
auf Anfrage mit der Option `include_applicability`. Die bisherigen Antworten
bleiben ohne diese Option verfügbar. Eine neue Planung ermittelt den
Preisbedarf. Die Übernahme von Kursen erfolgt weiterhin als eigener Vorgang.

Die automatisierten Prüfungen in [PR #96](https://github.com/zonfacter/steuerreport-v2-plan/pull/96)
decken den bestehenden API-Vertrag, den Status archivierter Vorschauen und
den Bedienweg für die erneute Planung ab.
