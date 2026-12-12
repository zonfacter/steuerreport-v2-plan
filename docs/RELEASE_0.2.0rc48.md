# Steuerreport V2 0.2.0rc48

Bitget-Importe melden kollidierende Spaltenüberschriften vor dem Speichern der
ersten Rohzeile. Gültige Spot-, Cross-Margin- und Futures-Formate verwenden
weiterhin ihren gewählten Importkontext.

Die V1-FX-Vorschau prüft den gebundenen SQLite-Snapshot auf eindeutige und
verarbeitbare Kurswerte. Fehlerhafte Zeilen bleiben mit einem Prüfgrund sichtbar.
Der bisherige HTTP-Import bleibt bis zur belegten Preis- und FX-Provenienz gesperrt.

[Changelog](../CHANGELOG.md)
