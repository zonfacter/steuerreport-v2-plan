# Steuerreport V2 0.2.0rc56

- Die Jahresprüfung im Dashboard bündelt die Quellenabfragen in zwei kurzen Lesetransaktionen. Die Gebührenprüfung nutzt die bereits eingelesenen Ereignisse. Eine frühere Freigabe wird nicht wiederverwendet.
- Bei Binance-Einzahlungen gleicht die Kurszuordnung die Originalspalten mit Netzwerk, Betrag, Transaktionskennung und Buchungszeit ab. Bei Pionex führen widersprüchliche Münzangaben zur Prüfung.
- Der Marktpreisabruf verändert weder historische Kurse noch steuerliche Buchungen. Für nicht native Token genügt das Netzwerk allein weiterhin nicht.
