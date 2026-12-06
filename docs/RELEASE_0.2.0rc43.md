# Steuerreport V2 0.2.0rc43

Der Offline-Abgleich vergleicht Buchungen, FIFO-Lose und gespeicherte Steuerzeilen
aus konsistenten Datenbankkopien. Er weist fehlende oder mehrdeutige Zuordnungen
aus und rechnet die Detailbeträge für die gewählte Vergleichsbasis nach.
[Anleitung zum Offline-Vergleich](audit/BUCHUNGEN-ALT-DOCKER-OFFLINE.md)

Der bestehende Abgabeaudit zeigt für den aktuellen Steuerlauf die Zuordnung der
Steuerzeilen zu ihren FIFO-Ursprungslosen. Wo der Lauf sie gespeichert hat,
weist der Audit die gewählten Preis- und FX-Referenzen je Ereignis aus. Fehlende
Referenzen und Grenzen archivierter Vergleichsdaten bleiben sichtbar.

Der Releasekandidat enthält zudem die Portfolio-Anzeige zum Kursalter, die
V1-FX-Prüfhinweise, die MEXC-Belegzuordnung und die Docker-Restore-Prüfungen aus
dem [Changelog](../CHANGELOG.md).
