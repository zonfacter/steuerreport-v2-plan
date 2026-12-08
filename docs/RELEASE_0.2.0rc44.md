# Steuerreport V2 0.2.0rc44

Die Quellenhistorie erkennt eindeutige USDT-Eigentransfers von Binance Spot
zu Bitget Spot auf BSC. Dafür müssen beide kontogebundenen API-Originale
denselben Transaktionshash, dieselbe Zieladresse und dieselbe Menge belegen.
Die abgeschlossene Binance-Auszahlung muss die Gebühr ausdrücklich mit null
ausweisen. Eine andere USDT-Bewegung im möglichen Abbuchungszeitraum oder
eine mehrdeutige Buchungsreihenfolge führt zur manuellen Prüfung.

Der Transfer wird einmal je Konto gebucht und als ein interner Geldfluss
angezeigt. Das kontobezogene FIFO erhält die ursprünglichen Anschaffungsdaten
und EUR-Kosten und stellt die Menge nach dem Zugang bei Bitget bereit.
Fehlender Ursprungsbestand bleibt offen. Der gewählte FIFO-Modus wird
beibehalten. Altdaten ohne die beiden kontogebundenen Originale werden durch
die Regel nicht nachträglich umgebucht.
