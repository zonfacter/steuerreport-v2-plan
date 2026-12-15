# Helium-Auszahlungen und Rückgaben aus Jupiter-Aufträgen

Dieses Kapitel beschreibt, was der Import automatisch zuordnet und wie sich ein älterer Stand vor einer Neuberechnung prüfen lässt.

## Was ändert sich beim Update?

Die Installation allein ändert keine bestehenden Jahresrechnungen. **Prüfen** weist auf erhaltene Delegationen und vollständig stornierte Aufträge hin, die im Altstand noch anders zugeordnet sind. Eine vollständige Neuberechnung im Dashboard verarbeitet alle gespeicherten Originale erneut. Die Hinweise sperren den Export nicht.

1. Vor dem Wechsel eine Sicherung mit Datenvolume, privater Konfiguration und Schlüssel erstellen und auf einer isolierten Maschine prüfen.
2. Im Dashboard **Technische Prüfdetails und zentrale Neuberechnung** öffnen und **Bestehende Daten neu berechnen** wählen. Der Dialog nennt die betroffenen Auswertungen. Auch ein Teilimport prüft alle miteinander verbundenen Quelldateien erneut. Enthält eine davon weitere Token oder Jahre, bezieht der Import auch deren Vergleichsgruppen ein. Jede betroffene Datei wird dabei nur einmal normalisiert.
3. Im betroffenen Jahr die Erträge, Anschaffungskosten, Veräußerungserlöse und offenen FIFO-Mengen prüfen. Auch die Folgejahre vergleichen. Ein anderer Losverbrauch kann spätere Haltedauern und die Aufteilung in steuerpflichtige und steuerfreie Vorgänge ändern.
4. Eine neue Berechnung ist keine Bestätigung der steuerlichen Einordnung. Alte Abgabestände verbleiben im Archiv. Nach fachlicher Prüfung die gewünschten Jahresstände und Exporte neu erzeugen.

## Helium

Solana verarbeitet Hotspot-Ausschüttungen und Delegationen über verschiedene Programme. Bei einem vollständigen RPC-Beleg prüft der Import Programm, ausgeführte Anweisung, Erfolg, Zeit, Transaktionsreferenz, Wallet, Tokenkennung und Mengenänderung. Bei einem flachen Altbeleg müssen Programm und Anweisung gemeinsam zur belegten Zahlungsart passen. Ein unvollständiger Protokollauszug darf nur einen Hinweis auslösen.

- `ClaimRewardsV0` und `ClaimRewardsV1` des Sub-DAO-Programms bleiben eigenständige Erträge. Sie gehen nicht in die Vergleichssumme für Mining ein.
- Die übernommene Vergleichsregel betrifft 2024 sowie HNT im Jahr 2025. Sie arbeitet weiterhin mit einer historischen Abweichung von höchstens zehn Prozent. Das ist eine Heuristik der Altanwendung. Sie belegt keine einzelne Zuordnung und begründet keine steuerliche Bagatellgrenze. Mehrere Wallets, vermischte Programme und widersprüchliche Belege schließen diese automatische Zuordnung aus. Für ältere Dateien gelten die eng begrenzten Eingabeformen des jeweiligen Importers.
- Sind Mining und passende Hotspot-Auszahlungen beide als Ertrag enthalten, zeigt die Prüfliste die Mengen je Jahr und Token. Eine Jahressumme allein genügt nicht zum Kürzen. Ein Übertrag über den Jahreswechsel ist möglich. Der Jahresvergleich berücksichtigt bei dokumentierten Monatsabrechnungen die Quellperiode, bei tatsächlichen Zeitstempeln Europe/Berlin.

Quellen sind die [Helium-Programme](https://docs.helium.com/network-data/solana-data/) und die Programmlogik für [ClaimRewardsV0](https://github.com/helium/helium-program-library/blob/master/programs/helium-sub-daos/src/instructions/delegation/claim_rewards_v0.rs) und [ClaimRewardsV1](https://github.com/helium/helium-program-library/blob/master/programs/helium-sub-daos/src/instructions/delegation/claim_rewards_v1.rs).

## Jupiter

Die Originalbuchung der Sperre und die Rückgabe bleiben sichtbar. Ein vollständig zurückgezahlter SPL-Limitauftrag erzeugt kein neues Anschaffungslos. Die reservierten Teilmengen stehen während der Sperre nicht für Zwischenverkäufe zur Verfügung. Beim Storno kehren sie mit ihrem ursprünglichen Datum und ihrer Kostenbasis in die FIFO-Reihenfolge zurück. Das interne Reservekonto macht den Verlauf im Bestands- und Geldflussbericht nachvollziehbar. Netzwerkgebühren bleiben beim ursprünglichen Vorgang.

Im globalen FIFO gehören auch auf anderen Konten erworbene und anschließend übertragene Lose zum gemeinsamen Bestand des jeweiligen Tokens. Bei der walletbezogenen Berechnung folgt die Reservierung dem Bestand der beteiligten Wallet. Ein interner Transfer ändert das Anschaffungsdatum nicht.

Der Nachweis setzt folgende Übereinstimmungen voraus.

- Initialisierung und Rückgabe haben verschiedene Transaktionsreferenzen, eindeutige Programmaufrufe und die richtige zeitliche Reihenfolge.
- Die Konten für Auftrag, Reserve, Eigentümer und Token, die Mint-Adresse, die Genauigkeit und sämtliche Einheiten passen zusammen.
- Der Auftrag erzeugt das Reservekonto. Die vollständige Rückgabe löst es wieder auf. Die Wallet- und Reservebewegungen gleichen sich in beiden Originalen aus.
- Reguläre Stornos der unterstützten V1- und V2-Formate brauchen den Eigentümer als Unterzeichner. Beim unterstützten V1-Ablauf muss die belegte Frist erreicht sein.
- Zusätzliche Ausführungen, Mehrdeutigkeiten oder Teilrückgaben verhindern eine pauschale Rücknahme. Ein belegter Fehlversuch mit unveränderten Tokenbeständen ist keine Ausführung.
- Die Regel für vollständige Rückgaben betrifft keine nativen SOL, keine laufenden Aufträge und keine Sparpläne. Für ausgeführte Geschäfte sind die tatsächlichen Gegenbeine und Gebühren getrennt nachzuweisen. Das bloße Etikett `income` einer alten Wallet-Zeile belegt keine Ertragsart.

Die Prüfung nutzt archivierte Programmanweisungen und Kontenänderungen. Sie sendet keine privaten Daten an einen RPC-Dienst. Ein Importbeleg mit Transaktionsreferenz ersetzt keine eigenständige kryptografische Bestätigung des Netzwerkzustands. Die Programmformate sind unter [Jupiter Trigger](https://developers.jup.ag/docs/trigger/v1/execute-order) und [Limit Order V1](https://www.helius.dev/parsed-data/jupiter/limit-order-v1) dokumentiert.

## Regressionsprüfung

`tests/unit/test_helium_claim_separation.py` und `tests/unit/test_jupiter_order_returns.py` verwenden synthetische Belege. Sie prüfen insbesondere den Teilimport in veränderter Reihenfolge, Wiederholungen, Ablehnung widersprüchlicher Originale, bereits vorhandene Jahresstände und Zwischenverkäufe während der Reservierung. Reale Empfangsadressen, Transaktionsreferenzen und finanzielle Ergebnisse gehören in die private Abnahme.
