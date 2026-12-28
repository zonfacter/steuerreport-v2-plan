# Steuerreport V2 0.2.0rc57

- Die Jahresprüfung baut den historischen Kursindex erst bei der ersten tatsächlichen Bewertung pro Dienstinstanz auf. Reine Auskünfte zu Losen, Berichten und Belegen lösen keinen vollständigen Preisabruf aus.
- Die Marktansicht prüft archivierte Solana-Einzeltransfers gegen die exakte Mint-Adresse im mitgelieferten Katalog. Signatur, Zeitpunkt, Konto, Richtung, Menge und Dezimalstellen müssen zum RPC-Beleg passen.
- Unklare Börsenbelege, abweichende Mint-Adressen und Spam-Hinweise bleiben offen. Die historischen Bewertungen, FIFO-Buchungen und Kriterien für die Freigabe bleiben unverändert.

## Messung und Grenzen

Die optionale Messung unter `tests/benchmarks/bench_annual.py` verwendet eine temporäre Datenbank mit 12.000 synthetischen Kursen. Die erste Messung isoliert die Kosten des Jahresstatus ohne Buchungen, die zweite prüft die Eingabebindung. Für einen Vergleich beide Versionen auf derselben Maschine mit derselben Testdatei ausführen. Die Messung ersetzt keine Kontrollrechnung mit Betriebsdaten.

In einer separaten Testumgebung mit den Projektabhängigkeiten und `pytest-codspeed==5.1.0` ausführen. CodSpeed ist keine Laufzeitabhängigkeit des Docker-Images.

```sh
CODSPEED_PROFILER_ENABLED=false CODSPEED_PERF_ENABLED=false codspeed run --mode walltime --skip-upload -- python -m pytest tests/benchmarks/bench_annual.py --codspeed
```
