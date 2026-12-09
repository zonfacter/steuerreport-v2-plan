# Steuerreport V2 0.2.0rc46

Der Jahres-ZIP-Export berücksichtigt die Stichtagsdatei der verwendeten
Datenbank. Sobald diese Datei bereitsteht oder sich ändert, erstellt die
Anwendung das ZIP mit dem aktuellen Stichtagsbericht neu. Das gilt auch
für Installationen mit benutzerdefiniertem DuckDB-Pfad.

Der Regressionstest prüft den Jahres-ZIP-Export mit einer separaten
Testdatenbank. Nach dem Wechsel der Stichtagsdatei muss das ZIP den aktuellen
Bericht enthalten. Der folgende Abruf muss dieselbe Datei aus dem Cache
liefern.
