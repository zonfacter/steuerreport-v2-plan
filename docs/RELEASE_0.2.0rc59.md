# Steuerreport V2 0.2.0rc59

- Im Dashboard zeigt die aufklappbare Übersicht „Börsenprodukte“ auch Produkte aus der Marktprüfung, die in der bewerteten Bestandsliste fehlen. Die Suche filtert bestätigte Produkte und offene Nachweise gemeinsam.
- Angezeigt werden die Marktkennung, die geprüften Quellen und die Regelversion. Bei einer offenen Migration nennt die Übersicht den fehlenden Nachweis. Die Ansicht ändert weder Bestände noch Steuerwerte.

## Prüfung und Grenzen

Im Bereich **Dashboard → Bestände → Börsenprodukte** sind die im Kursjournal geprüften Börsenprodukte unabhängig von der Bestandsbewertung einsehbar. Die Übersicht setzt eine vorhandene Kursprüfung voraus. Einträge ohne bestätigten Nachfolger bleiben offen. Die [Produktregeln aus rc58](RELEASE_0.2.0rc58.md) gelten unverändert.

Der Browsertest in `scripts/check_historical_prices_browser_v2.py` prüft mit synthetischen Ergebnissen eine bestätigte Zuordnung, einen offenen Migrationsnachweis und die Filterung der Liste. Für diese Prüfung wird kein externer Kurs abgerufen.
