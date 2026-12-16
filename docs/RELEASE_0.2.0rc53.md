# Steuerreport V2 0.2.0rc53

- Die Preisansicht überspringt die Abfragen der Portfolioübersicht. Beim Wechsel der Ansicht bricht der Browser ausstehende Lesezugriffe ab.
- Die Portfolioübersicht lädt zuerst die Bestände. Fehlgeschlagene Bereiche lassen sich einzeln erneut laden. Die Risikoprüfung verwendet denselben kurzzeitig gespeicherten Stand wie die Übersicht.
- Im Dashboard lassen sich Marktpreise manuell abrufen und der Tagesplan einstellen. Externe Abrufe erfordern eine Bestätigung. Marktbeobachtungen bleiben vom Preisledger und der Steuerberechnung getrennt.

Die Gültigkeit des gemeinsamen Portfoliostands beträgt höchstens zehn Sekunden. Die vorhandene Invalidierung bei Datenänderungen gilt weiterhin. Ein Ansichtswechsel kann laufende serverseitige Berechnungen noch zu Ende laufen lassen. Die Schnittstellen, das Datenmodell, die Steuerberechnung und der Export mit Hinweisen bleiben unverändert.
