# Steuerreport V2 0.2.0rc41

Unter **Berichte & Belege** lassen sich Jahres-PDFs und Beleg-ZIPs auch bei
offenen Prüfpunkten herunterladen. Der Dialog nennt die konkreten Hinweise.
**Trotz Hinweisen exportieren** bestätigt den Download. Die Unterlagen führen
die Hinweise auf und zeigen den fachlichen Abgabestatus separat.

- Jahres-PDFs zeigen ohne Steuerlauf die vorhandenen Nachweise und kennzeichnen
  fehlende FIFO-Werte als „Nicht berechnet“.
- Jahres-PDFs enthalten steuerpflichtige und steuerfreie FIFO-Zeilen.
- Archivierte Dateien werden beim Abruf auf Integrität geprüft.

## Prüfnachweise

Die betroffenen Backend- und Browser-Tests decken den Abbruch, die Bestätigung
und den Download bei offenen Prüfpunkten ab. Im isolierten Docker-Prüfstand
wurden für 2025 das technische PDF, das Jahres-PDF und das ZIP mit
Gebührenhinweisen heruntergeladen.

Weitere Änderungen seit rc40 sind im [Changelog](../CHANGELOG.md) aufgeführt.
