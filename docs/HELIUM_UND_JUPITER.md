# Helium-Auszahlungen und Jupiter-Limitaufträge

Dieses Kapitel beschreibt, was der Import automatisch zuordnet und wie sich ein älterer Stand vor einer Neuberechnung prüfen lässt.

## Was ändert sich beim Update?

Die Installation allein ändert keine bestehenden Jahresrechnungen. **Prüfen** weist auf erhaltene Delegationen sowie vollständig stornierte und abgeschlossene Handelsaufträge hin, die im Altstand noch anders zugeordnet sind. Eine vollständige Neuberechnung im Dashboard verarbeitet alle gespeicherten Originale erneut. Die Hinweise sperren den Export nicht.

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

### Vollständige Rückgabe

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

### Vollständig ausgeführte und teilweise zurückgezahlte Aufträge

Die Anwendung bucht eine Ausführung als Tausch, wenn sich der geschlossene Auftrag in den Originalen vollständig nachvollziehen lässt. Die Regel unterstützt die belegten Versionen von `PreFlashFillOrder` und `FlashFillOrder`. Wiederkehrende Käufe, offene Aufträge und unbekannte Programme erfordern eine eigene Prüfung.

1. Die Anwendung vergleicht den Einsatz mit der Reserve bei Eröffnung. Jede spätere Ausführung muss exakt an den vorherigen Kontostand anschließen. Für Ausführungen derselben Reserve innerhalb einer Sekunde bestimmt der abnehmende Bestand die Reihenfolge. Unabhängige Buchungen behalten ihren Platz.
2. In jedem Original müssen die ausgeführte Entnahme, die Zahlung an die eigene Wallet, die separate Provision und die Konten des Programms zusammenpassen. Für das neuere Format prüft die Anwendung zusätzlich das [Handelsereignis](https://trawl.run/data/jupiter-limit-order-v2). Eine fehlgeschlagene Anweisung zählt nur bei nachweislich unveränderten Tokenbeständen als wirkungslos.
3. Der Auftrag muss nach der letzten Ausführung aufgelöst oder der exakte Rest zurückgezahlt sein. Ein weiterer widersprüchlicher Beleg verhindert die automatische Zuordnung des ganzen Auftrags. Beim Teilimport werden frühere Ausführungen und Rückzahlungen erneut aus den Originalen erzeugt.
4. Eine nachgewiesene Provision in der Empfangswährung bleibt als Gebühr sichtbar. Der Bestand wächst nur um den Nettozugang. Wenn bei der ganzzahligen Verteilung eine kleinste Einheit übrig bleibt, zählen ausschließlich die tatsächlich gezahlten Beträge. Die Regel erkennt das geprüfte Gebührenformat von einem Promille. Andere Modelle müssen gesondert belegt werden.
5. Die Gegenleistung kommt aus der Auftragsreserve. Beim endgültigen Storno des Restbetrags gelangen nur die noch ungenutzten Lose an die ursprüngliche Wallet zurück. Bei Auszahlungen in SOL erscheint eine mitgezahlte Kontomiete als gesonderter Transfer mit demselben Originalbeleg.

### SOL-Kontomiete und Netzwerkentgelte

Die reservierte Miete für das Auftragskonto und das zugehörige Tokenkonto wird anhand der Kontoänderungen bei Einrichtung und Schließung geprüft. Nur bei vollständigem Nachweis kehren die Lose mit den ursprünglichen Anschaffungskosten zurück. Bereits in den SOL-Salden enthaltene Gebühren und deren technische Ausgleichsbuchungen sind keine neue Einnahme. Die ursprüngliche Netzwerkgebühr bleibt erhalten.

Eine zusätzlich nachgewiesene Einrichtung eines eigenen leeren Tokenkontos erscheint im Zahlungsfluss separat unter **Solana-Tokenkonto**. Die Erstattung der Auftragsmiete schließt dieses weitere Konto nicht automatisch. Eine spätere Rückerstattung dieses zusätzlichen Betrags benötigt einen eigenen Beleg.

Die globale FIFO-Rechnung und die Wallet-Vorschau v54 halten die zugehörigen SOL-Lose gesondert. Sie bleiben bis zum nachgewiesenen Rückfluss für andere Verkäufe gesperrt. Die Prüfung umfasst Konto, Eigentümer, Token, Empfänger, Betrag und zeitliche Reihenfolge. Eine spätere Wiedereröffnung desselben Kontos beginnt eine eigene Bindung. Ein innerhalb einer einzigen Transaktion eröffnetes und wieder geleertes Konto verändert den über den Tag hinaus gebundenen Bestand nicht.

Bei mehreren Zahlungen im selben Beleg kann der Nettoabgang trotz Erstattung positiv ausfallen. Ein nachgewiesener Weitertransfer von Wrapped SOL bleibt dabei ein eigener Abgang. Aus der Schließung allein folgen weder Kaufpreis noch Verkaufserlös. Widersprüchliche Belege lösen keine automatische Erstattung aus.

### Steuerliche Kontrolle

Bei der geteilten Tauschbewertung zeigt die Kursansicht den erhaltenen Token als Grundlage des Erlöses und den abgegebenen Token als Grundlage der Anschaffungskosten. Bei einem Ersatzkurs den ausgewiesenen Grund prüfen. Die technische Zuordnung einer Provision zur Zahlung entscheidet noch nicht über einen steuerlichen Abzug. Einen bereits im Nettozugang enthaltenen Betrag nicht zusätzlich abziehen.

Für das Privatvermögen beschreibt das [BMF-Schreiben vom 6. März 2025, Rn. 58 bis 62](https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Einkommensteuer/2025-03-06-einzelfragen-kryptowerte-bmf-schreiben.pdf?__blob=publicationFile&v=2) den Tausch, die Verwendungsreihenfolge und die walletbezogene Betrachtung. Die globale FIFO-Rechnung kann Lose anderer Konten auswählen. Sie dient beim Abgleich als Vergleichsrechnung. Vor einer fachlichen Freigabe die Herkunft der Lose, die gewählte Methode und ihre Fortführung je Wallet prüfen. Eine Vorschau stellt die laufende Berechnung nicht um.

### Neue Solana-Importe

Die Prüfung akzeptiert die archivierte Form `raw_row` oder das aktuelle Format `raw_transaction` des direkten Abrufs. Beim aktuellen Format prüft sie die Originalbewegungen mit derselben Tokenzuordnung wie der Import. Bei einem gespeicherten Historienabruf müssen zusätzlich Konto, Transaktionsreferenz, Quelle und Prüfsumme des Abrufs stimmen. Gemischte oder unvollständige Formate genügen nicht. Wenn sich der native SOL-Saldo bei einer Token-Ausführung nicht ändert, ist keine künstliche SOL-Nullzeile erforderlich. Bei Helium braucht eine direkte Delegationszahlung den vollständigen Beleg des Sub-DAO-Programms. Eine normale Hotspot-Auszahlung bleibt im direkten Import ein Transfer.

## Regressionsprüfung

`tests/unit/test_helium_claim_separation.py` und `tests/unit/test_jupiter_order_returns.py` verwenden synthetische Belege. Sie prüfen insbesondere den Teilimport in veränderter Reihenfolge, Wiederholungen, Ablehnung widersprüchlicher Originale, bereits vorhandene Jahresstände und Zwischenverkäufe während der Reservierung. Weitere Tests decken Ausführungsketten, Rückerstattungen der Kontomiete, Ausgleichsbuchungen, Wiederholungen und die vollständige Rücknahme einer fehlgeschlagenen Zuordnung ab. Reale Empfangsadressen, Transaktionsreferenzen und finanzielle Ergebnisse gehören in die private Abnahme.
