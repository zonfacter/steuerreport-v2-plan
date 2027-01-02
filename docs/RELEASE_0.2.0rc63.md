# Steuerreport V2 0.2.0rc63

## Deutsch

### Was ist neu?

- **CSV** prüft Zahlen bei der Vorschau und beim Import. Bei einem Fehler korrigieren Sie die genannte Zeile in einer Kopie. Verwenden Sie in eigenen Mengenfeldern zum Beispiel `1234.56`. Behalten Sie die Originaldatei.
- **Sparkasse** trennt die Hauptbelastung von einem darin enthaltenen Entgelt. Mehrdeutige Beträge bleiben offen. Kontrollieren Sie die Buchung anhand des CAMT-Nachweises.
- **FIFO** kennzeichnet fehlende Tauscherlöse oder Anschaffungskosten und Gebühren, die den Eingang erreichen oder übersteigen. Offene Werte können spätere Verkäufe betreffen. Prüfen Sie die Teilsummen, ergänzen Sie belegte Werte und rechnen Sie ab der ältesten betroffenen Buchung erneut. Ein bestätigter Export mit Hinweisen bleibt möglich.
- **Steuerjahre** berücksichtigen offene Lose, Einkünfte, Buchungen und das laufende Jahr in Berlin. Der neue Umfang `available_years` schließt vorhandene Jahre ab 2021 ein. Explizite historische Zeiträume bleiben erhalten. Die Auswahl eines Jahres ändert keine steuerlichen Parameter.

### Vor und nach dem Update

1. Sichern Sie das Datenvolume einschließlich Einstellungen, Vault-Schlüssel und zugehörigem Image. Testen Sie die Wiederherstellung getrennt.
2. Vergleichen Sie auf der Kopie Originalzeilen, Salden, FIFO-Lose, Gebühren und Jahreswerte. Prüfen Sie auch die Folgejahre. Der reine Start veranlasst keine Korrektur historischer Buchungen. Alte CSV-Dateien werden nicht automatisch neu importiert.
3. Ein FIFO-Neulauf kann die abgeleiteten Tabellen für offene Bewertungen erweitern. Erneuern Sie den Methodenprüfstand für den aktuellen Lauf. Vergleichen Sie die Beträge und Hinweise in PDF und ZIP. Archivierte Berichte bleiben eigenständige Nachweise.
4. Verwenden Sie für einen Rückfall das frühere Image mit der dazu passenden Sicherung. Sichern Sie zwischenzeitlich entstandene Buchungen vorher separat. [Sicherung und Wiederherstellung](DOCKER_BACKUP_RESTORE.md)

**Gebühren in einem dritten Token.** Fehlt der historische Kurs, wird die Menge weiterhin abgezogen. Der Erlös der Gebührenzeile kann vorläufig mit null angesetzt sein. Der Hinweis `fee_token_valuation_missing` kennzeichnet die ausstehende Bewertung.

## English

### Changes

- **CSV** validation checks the same numeric fields in preview and import. Correct the reported row in a working copy. Enter quantities such as `1234.56` without grouping separators. Keep the original file.
- **Sparkasse** processing separates the principal debit from a fee already included in it. Review ambiguous amounts against the CAMT record.
- **FIFO** flags missing swap proceeds and acquisition costs, as well as fees equal to or above the amount received. Later sales may also be affected. Review subtotals and rerun the calculation from the earliest affected entry after supplying evidence. Exports remain available after acknowledging warnings.
- **Year selection** includes open lots, income, transactions and the current year in Berlin. The new `available_years` scope covers available years from 2021 onward. Explicit historical periods remain supported. Selecting a year leaves tax parameters unchanged.

**Separate fee token.** A fee paid in a third token without a historical price still consumes its quantity. The fee line may carry provisional proceeds of zero. The warning `fee_token_valuation_missing` requires a separate valuation check.

### Upgrade and rollback

1. Back up the data volume, settings, vault key and corresponding image. Restore the backup in isolation.
2. Compare source rows, balances, FIFO lots, fees and annual amounts, including subsequent years. Startup does not change historical transactions or reimport old CSV files.
3. A FIFO rebuild can extend the derived tables to record pending valuations. Refresh the methodology snapshot for the current run. Check the amounts and warnings in the PDF and ZIP. Archived reports retain their original scope.
4. To roll back, use the previous image with its matching backup. Preserve any intervening transactions separately first. [Backup and restore guide](DOCKER_BACKUP_RESTORE.md)
