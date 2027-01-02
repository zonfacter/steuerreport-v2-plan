# Changelog

## Unreleased

## 0.2.0rc63 - 2027-01-02 (Releasekandidat / Release candidate)

### Deutsch

- FIFO weist fehlende Tauschwerte und Gebühren ab der Höhe des Zugangs zur Prüfung aus. Die Jahresansicht kennzeichnet Teilsummen. Belegte Nullwerte bleiben unterscheidbar (#149, #152).
- CSV-Vorschau und Import prüfen Mengen und Gebühren nach gemeinsamen Regeln. Bei Sparkassenauszügen bleibt die Hauptbelastung vom ausgewiesenen Entgelt getrennt (#150, #151).
- Die Jahresauswahl umfasst auch Käufe ohne Verkauf und reine Einkommensjahre. Neue Jahresprüfungen berücksichtigen den verfügbaren Zeitraum. Historische Berichte behalten ihren Umfang (#148, #155).
- [Anleitung zu Update, Prüfung und Rückweg](docs/RELEASE_0.2.0rc63.md)

### English

- FIFO flags missing swap values and fees at or above the received amount. Annual results identify subtotals and distinguish documented zeros from missing values (#149, #152).
- CSV previews and imports share numeric validation. Sparkasse statements keep the principal debit separate from fees already included in it (#150, #151).
- The year selector includes years with purchases only or income only. New annual reviews cover the available years. Archived reports keep their original scope (#148, #155).
- [Upgrade, verification and rollback instructions](docs/RELEASE_0.2.0rc63.md)

## 0.2.0rc62 - 2027-01-02 (Releasekandidat / Release candidate)

### Deutsch

- Webimporte verwenden die vom Betreiber festgelegten Import- und Nachweisverzeichnisse. Die Installation kann darin Unterordner wählen. Dateien außerhalb dieser Bereiche und Verknüpfungen werden abgelehnt.
- Solana-Abfragen verwenden feste HTTPS-Ziele. Der Dienst gibt gespeicherte Anbieterschlüssel nur an den zugehörigen Anbieter weiter. Die [Release-Hinweise](docs/RELEASE_0.2.0rc62.md) beschreiben die Konfiguration weiterer Dienste.
- Downloadlinks, Fehlerausgaben und die Anzeige des Anbieters in lokalen Prüfberichten wurden angepasst. Das Frontend verwendet Vite 6.4.6 und semver 6.3.2.
- Steuerberechnung, FIFO und bestehende Belege bleiben unverändert.

### English

- Web imports use operator-defined import and evidence directories. The setup page can select subdirectories. Links and paths outside those directories are rejected.
- Solana requests use fixed HTTPS destinations. Saved provider credentials are only sent to their intended provider. See the [release notes](docs/RELEASE_0.2.0rc62.md) for additional service configuration.
- This update tightens download links, error responses and provider labels in local audit reports. The frontend uses Vite 6.4.6 and semver 6.3.2.
- Tax calculations, FIFO and existing evidence are unchanged.

## 0.2.0rc61 - 2026-12-29 (Releasekandidat / Release candidate)

### Deutsch

- Die Transaktionsliste und die Details kennzeichnen beim [Crypto.com-Import](docs/CRYPTO_COM_BELEGE.md) den abgeglichenen Kontoauszug und das abgelöste BTC-Ersatzlos. Die Belege bleiben sichtbar, ohne den Bestand zu erhöhen.
- Der historische EUR-Kursnachweis erklärt die Auszahlungsgebühr und zeigt die Prüfsummen der lokalen Kursdatei und gegebenenfalls des EZB-Belegs. Die Links aus regulären Kursvorschauen bleiben erhalten.
- Der Docker-Workflow kennzeichnet die beiden isolierten Testcontainer für den Build und die Gegenprüfung nach dem Download. Die Schutzprüfung für Betriebsdaten bleibt aktiv.
- Die steuerliche Berechnung ist gegenüber rc60 unverändert. Bereits zugeordnete Belege müssen für die Anzeige nicht erneut eingelesen werden.

### English

- The transaction list and details identify the matched account statement and the superseded BTC opening lot for the [Crypto.com import](docs/CRYPTO_COM_BELEGE.md). Both supporting records remain visible without increasing the balance.
- The historical EUR valuation explains the withdrawal fee and displays the checksums of the local price file and any ECB exchange-rate record. Existing links to price preview evidence remain available.
- The Docker workflow labels its isolated test containers during the build and after a fresh pull. Production data safeguards stay in place.
- This update preserves the rc60 calculation. Existing users can view matched records without reimporting the evidence.

[Versionshinweise / Release notes](docs/RELEASE_0.2.0rc61.md)

## 0.2.0rc60 - 2026-12-29 (Releasekandidat / Release candidate)

### Deutsch

- Der [lokale Belegimport](docs/CRYPTO_COM_BELEGE.md) führt die historische MXC-Auszahlung bei Pionex, den Tausch in BTC bei Crypto.com und die Binance-Gutschrift zusammen. Die Regel gleicht die Originalzeilen und beide Blockchain-Auszüge vor der Übernahme erneut ab.
- Die Gutschrift zählt einmal. Der zusätzliche Kontoauszug und das bisherige EUR-Ersatzlos bleiben als Belege erhalten. Eine erneute Verarbeitung derselben Eingaben erzeugt keine weiteren Lose.
- Die FIFO-Berechnung führt die Anschaffungshistorie fort und ordnet beide Auszahlungsgebühren dem jeweiligen Quellkonto zu. Die Kursdetails zeigen getrennte Marktwerte für Erlös und Anschaffung, abgeschlossene Minutenkurse und die verwendete EUR-Umrechnung.
- Die Jahresprüfung und der Kursabruf erkennen die Belegkurse ausschließlich für die jeweils zugehörige Buchung. Selbst zeitgleiche Geschäfte brauchen ihren eigenen Kurs.
- Der mehrteilige Blockchain-Nachweis bleibt getrennt von der Netzwerkkennung. Der BTC-Zugang behält seine bestätigte Zuordnung.
- Die Regel gilt für die dokumentierte Route mit historischem ERC-20-MXC. Eine spätere Tokenmigration, der allgemeine Crypto.com-CSV-Import und eine automatische steuerliche Freigabe sind nicht enthalten.

### English

- The [offline receipt importer](docs/CRYPTO_COM_BELEGE.md) reconciles the historical MXC withdrawal from Pionex, the BTC swap on Crypto.com and the Binance credit. It rechecks the original rows and both blockchain records before applying the import.
- The credit is counted once. The additional account statement and the temporary EUR opening lot remain available as evidence. Reprocessing the same inputs creates no additional lots.
- FIFO carries the acquisition history across accounts and charges each withdrawal fee to its source account. Valuation details show separate proceeds and acquisition values, completed one-minute candles and the EUR conversion.
- Annual checks and price requests recognize each receipt price only for the matching event. Other trades at the same time still require their own prices.
- The cross-chain proof stays separate from the network field. The BTC credit keeps its verified identity.
- The rule covers the documented legacy ERC-20 MXC route. Later token migrations, a general Crypto.com CSV importer and automatic tax approval are outside this release.

[Versionshinweise und Überblick seit rc47 / Release notes and summary since rc47](docs/RELEASE_0.2.0rc60.md)

## 0.2.0rc59 - 2026-12-29 (Releasekandidat)

- Im Dashboard zeigt die aufklappbare Übersicht „Börsenprodukte“ auch Produkte aus der Marktprüfung, die in der bewerteten Bestandsliste fehlen. Die Suche filtert bestätigte Produkte und offene Nachweise gemeinsam.
- Angezeigt werden die Marktkennung, die geprüften Quellen und die Regelversion. Bei einer offenen Migration nennt die Übersicht den fehlenden Nachweis. Die Ansicht ändert weder Bestände noch Steuerwerte.

## 0.2.0rc58 - 2026-12-29 (Releasekandidat)

- Die Marktansicht prüft Börsenprodukte aus Originalen von Binance, Binance Simple Earn, Bitget und Pionex. Sie zeigt die Quellen, die Regelversion und die Marktkennung an.
- Bei unvollständigen Belegen, unklarer Migration, abweichenden Verträgen oder Spamverdacht bleibt der automatische Abruf für die betroffene Position aus.
- Die Zuordnung gilt nur für die Marktansicht. Sie ändert keine Importdaten, historischen Preise, FIFO-Lose oder Steuerberechnungen.

## 0.2.0rc57 - 2026-12-29 (Releasekandidat)

- Die Jahresprüfung baut den historischen Kursindex erst bei der ersten tatsächlichen Bewertung pro Dienstinstanz auf. Reine Auskünfte zu Losen, Berichten und Belegen lösen keinen vollständigen Preisabruf aus.
- Die Marktansicht prüft archivierte Solana-Einzeltransfers gegen die exakte Mint-Adresse im mitgelieferten Katalog. Signatur, Zeitpunkt, Konto, Richtung, Menge und Dezimalstellen müssen zum RPC-Beleg passen.
- Unklare Börsenbelege, abweichende Mint-Adressen und Spam-Hinweise bleiben offen. Die historischen Bewertungen, FIFO-Buchungen und Kriterien für die Freigabe bleiben unverändert.

## 0.2.0rc56 - 2026-12-16 (Releasekandidat)

- Die Jahresprüfung im Dashboard bündelt die Quellenabfragen in zwei kurzen Lesetransaktionen. Die Gebührenprüfung nutzt die bereits eingelesenen Ereignisse. Eine frühere Freigabe wird nicht wiederverwendet.
- Bei Binance-Einzahlungen gleicht die Kurszuordnung die Originalspalten mit Netzwerk, Betrag, Transaktionskennung und Buchungszeit ab. Bei Pionex führen widersprüchliche Münzangaben zur Prüfung.
- Der Marktpreisabruf verändert weder historische Kurse noch steuerliche Buchungen. Für nicht native Token genügt das Netzwerk allein weiterhin nicht.

## 0.2.0rc55 - 2026-12-16 (Releasekandidat)

- Die Bestandsansicht gibt gespeicherten Marktkursen bis zu zwei Sekunden Vorsprung vor der Jahresprüfung. Die Bestände bleiben auch bei verzögerten Kursantworten sichtbar.
- Fehlende Börsennachweise werden je Position nach Quelle, Rolle, Häufigkeit und Ursache erklärt. Die Zuordnungsregeln und steuerlichen Werte bleiben unverändert.
- Die Offline-Prüfung für Jupiter berücksichtigt mehrteilige Ausführungen und kontrolliert separate Schlussbelege gekoppelter Zusatzaufträge.

## 0.2.0rc54 - 2026-12-16 (Releasekandidat)

- Das Dashboard lädt die Quellenübersicht zusammen mit dem Jahresstatus und vermeidet eine doppelte Prüfung.
- Der Marktpreisabruf wertet zusätzliche Börsenfelder aus und erklärt übersprungene Positionen.
- Bei verlorener Antwort auf einen Verbindungstest oder eine Synchronisation prüft die Oberfläche den lokalen Auftrag vor dem erneuten Abruf.
- Jupiter-Perpetuals lassen sich offline mit archivierten Belegen vergleichen. Die Prüfung verändert keine Steuerdaten.

## 0.2.0rc53 - 2026-12-16 (Releasekandidat)

- Die Preisansicht überspringt die Abfragen der Portfolioübersicht. Beim Wechsel der Ansicht bricht der Browser ausstehende Lesezugriffe ab.
- Die Portfolioübersicht lädt zuerst die Bestände. Fehlgeschlagene Bereiche lassen sich einzeln erneut laden. Die Risikoprüfung verwendet denselben kurzzeitig gespeicherten Stand wie die Übersicht.
- Im Dashboard lassen sich Marktpreise manuell abrufen und der Tagesplan einstellen. Externe Abrufe erfordern eine Bestätigung. Marktbeobachtungen bleiben vom Preisledger und der Steuerberechnung getrennt.

## 0.2.0rc52 - 2026-12-16 (Releasekandidat)

- Beim Erstellen eines Jahresberichts liest der Dienst die PDF-Daten in
  einer gemeinsamen DuckDB-Lesetransaktion. Die Docker-Statusprüfung kann
  dabei und bei der abschließenden Prüfung der Laufbindung weiterhin die
  gespeicherte Schemaversion abfragen. Andere Fachzugriffe warten wie
  bisher. Bei geänderten Eingaben wird der Bericht verworfen. Die Ablage
  der PDF-Dateien und der Eintrag ins Archiv bleiben exklusiv geschützt.
- Die beiden Backend-Testgruppen melden einen unerwartet beendeten
  Testprozess auch dann als Fehler, wenn alle einzelnen Tests schon
  bestanden sind. Sie starten abgestürzte Prozesse nicht automatisch neu.
  Jede Gruppe hat für den Testschritt 45 Minuten Zeit. Die unabhängigen
  Referenz- und Browserprüfungen bleiben unverändert.
- Beim Lesen archivierter Prüfberichte vergleicht die Anwendung den Inhalt
  zweimal über dieselbe geöffnete Datei. So erkennt sie auch abweichende
  Bytes bei unveränderter Dateigröße und identischen Zeitstempeln. Beim
  erneuten Ablegen bleibt ein abweichendes Original unangetastet.
  Für das JSON eines Prüfberichts gilt unter Python 3.11 und 3.12 dieselbe
  Höchsttiefe von 512 Objekten oder Listen auf einem Pfad inklusive Wurzel.
- Der Bitget-Spot-Import liest die Angabe `+8 UTC` im Finanzbuch als
  UTC+08:00. Vorschau und Import melden widersprüchliche Zeiten vor dem
  Speichern. Bei der erneuten Normalisierung bleiben die Originalzeilen,
  Ereignis-IDs und manuellen Korrekturen erhalten.
- Dashboard und Prüfhinweise respektieren bestätigte leere Kontostände.
  Ältere Positionen bleiben als Beleg erhalten. Fehler beim Abruf löschen
  keinen bestätigten Bestand. Auch Coinbase nutzt die gemeinsame Zuordnung.
- Pionex meldet einen abgelaufenen API-Schlüssel beim Verbindungstest,
  im Saldenabruf und beim Import der Handelshistorie getrennt. Unvollständige
  oder widersprüchliche Salden ersetzen den vorherigen Kontostand nicht.
- Der Helium-Import trennt belegte Delegationen von Hotspot-Auszahlungen.
  Er prüft ältere Zuordnungen bei ergänzenden Importen erneut und meldet
  parallel erfasste Mining- und Wallet-Erträge je Jahr und Token.
- Der Solana-Import prüft ältere und aktuelle RPC-Belege. Vollständig
  belegte Jupiter-Limitaufträge erhalten ihre Handelsgegenbeine, die
  gezahlte Provision und die exakte Restzahlung. Bei widersprüchlichen
  Originalen unterbleibt die automatische Zuordnung des gesamten Auftrags.
- Die globale FIFO-Rechnung und die Wallet-Vorschau v54 reservieren die
  ursprünglichen Lose bis zur Ausführung oder Rückgabe. Nachgewiesene
  SOL-Kontomiete wird vom Handelserlös getrennt. Der Bestandsverlauf
  und der Geldfluss zeigen interne Auftragsreserven.
- Zusätzlich eingerichtete eigene Tokenkonten binden ihre SOL-Lose bis
  zum gesondert nachgewiesenen Rückfluss. Eine Wiedereröffnung beginnt
  eine neue Bindung. Weitergeleitete Beträge bleiben getrennt.
- Vorhandene Rechnungen bleiben beim Update erhalten. Die Prüfliste
  meldet betroffene Altbuchungen ohne Exportsperre. Hinweise zum
  [Vorgehen und zu den Grenzen](docs/HELIUM_UND_JUPITER.md).

- Der Methodenbericht gleicht Herkunftsnachweise mit den einzelnen offenen
  Wallet-Zugängen ab. Bereits geklärte Käufe und Anfangsbestände können
  andere Lücken nicht mehr verdecken. Die Prüfung umfasst auch Transfers
  jenseits der ersten 1.000 angezeigten Zeilen. Vorhandene Berichte bleiben
  erhalten. Bitte den Methodenbericht vor der weiteren Prüfung erneuern.
- Die Wallet-Vorschau v51 schließt Gebühren und eingehende Onchain-
  Buchungen als Quelle eines vermuteten Gegenabgangs aus. Für Binance
  gelten engere Kriterien für Journalvorschläge. Ein widersprechender
  Pionex-Beleg kann eine andere Einzahlung nicht mehr erklären.
- Direkte Solana-Ausgaben können über die gespeicherten MintTo-Belege
  gruppiert geprüft werden. Der wirtschaftliche Anlass und Wert bleiben
  bis zur fachlichen Klärung offen.
- Die Quellenansicht ordnet Prüfhinweise in Sammelabfragen zu. Auch bei
  mehr als 20 Belegverweisen pro Hinweis zählen alle Treffer. Die
  Detailansicht zeigt wie bisher bis zu 20 verknüpfte Ereignisse.
- Der Jahresstatus ermittelt das Portfolio und die offenen Prüfungen pro
  Anfrage jeweils einmal. Vor einer möglichen Freigabe prüft die Anwendung
  die Bindung an den Datenstand erneut.
- Die Suche nach Software-Updates lässt die Bindung der Jahresberichte
  an den Steuerlauf unverändert. Ausgenommen sind die Einstellungen der
  Updateprüfung und ihr Zwischenspeicher. Geänderter Programmcode,
  Kurse oder steuerliche Einstellungen machen den alten Stand weiterhin
  ungültig.
- Während laufender Abfragen liest die Dienstprüfung die bestätigte
  Schemaversion über einen eigenen schreibgeschützten Cursor. Exklusive
  Vorgänge und die Initialisierung behalten ihre Sperren.

- Solana prüft beim erneuten Import den Gebührenzahler am Originalbeleg.
  Eine fremde Netzwerkgebühr mindert den eigenen Bestand bei eindeutigem
  Nachweis nicht. Frühere bestätigte Nullbuchungen bleiben bei fehlender
  Zuordnungsdatei anhand desselben Belegs nachvollziehbar.

- Die Archivprüfung unterscheidet Finanzbücher von Belegkopien. Bei
  Bitget prüft sie Dateiaufbau und Konto. Die Zuordnung zu einem Import
  erfordert eine passende Datei mit identischem Inhalt.
- Im Importassistenten bleiben die Bitget-Zeitzone, der Produktbereich und
  das Handelspaar je Datei erhalten. Eine Änderung erfordert eine neue
  Vorschau. Ein Wechsel der Quelle entfernt die alten Einstellungen.
  Sind alle Dateien schon vorhanden, zeigt der Assistent das Ergebnis
  direkt an und fordert keine weitere Prüfung an.
- Der kontogebundene Spot-Import gleicht das Finanzbuch mit den
  Ausführungen ab. Bei übereinstimmenden Mengen und Gebühren bleibt
  jede Ausführung mit ihrem Preis erhalten. Die Reihenfolge der beiden
  Dateien ändert den Bestand nicht. Ein vorliegender Ausführungsbeleg
  allein löst keine Bestandsbuchung aus.
- Bei alten Bitget-Spot-Importen ohne Kontobindung kann ein Betreiber
  beide Originale auf einer getrennten Datenkopie abgleichen. Der
  Prüfplan zeigt die Auswirkung pro Jahr und prüft bei der Übernahme
  erneut Dateiinhalt und Ausgangsstand. [Anleitung](docs/BITGET_SPOT_ARCHIV.md)
- Bitget erkennt getrennt ausgewiesene USDT-Gebühren für Long- und
  Short-Liquidationen anhand derselben Finanzbelege. Der erneute Import
  behält Konto, Rohzeile und den einmaligen Gebührenabzug.
- Die Ledger-Historie reicht bis zum Abfragezeitpunkt. Sie bietet vier
  rollierende Zeiträume und kennzeichnet Lücken. Bestände zeigen ihre
  Mengenquelle und ungeprüfte Wallet-Symbole getrennt.
- Ein optionaler Tagesabruf sammelt Marktbeobachtungen außerhalb der
  Steuerdatenbank. Die Einrichtung umfasst Zeitzone, Tageslimit und
  Abbruch. Die Voreinstellung bleibt ausgeschaltet. Nach einer
  Wiederherstellung kann der Benutzer den pausierten Plan bestätigen,
  auch während der Hintergrunddienst den nächsten Termin prüft.
- Die historische Kursprüfung vergleicht V1-Kandidaten mit den Originalen
  für den USD-Kurs und den EUR-Wechselkurs direkt im Browserablauf.
  Widersprüchliche Identitäten bleiben offen.
- Der Offlinevergleich prüft zusätzlich die gespeicherten Derivatebeträge
  und die Erhaltung der Quellen und Archivbezüge.
- Die Imageprüfung lädt nach dem Neustart die archivierte PDF-Datei
  über die ausgelieferte Oberfläche und prüft ihre SHA-256-Summe.
- Das Softwarepaket enthält die MEXC-Vorlage. Benutzerhandbuch, Importhilfe
  und KI-Leitfaden tragen dieselbe Version.

## 0.2.0rc51 - 2026-12-13 (Releasekandidat)

- Gebühren im erhaltenen Token eines Krypto-Swaps zeigen im Kursnachweis
  und Jahres-ZIP den belegten EUR-Referenzwert samt Preisquelle. Bei offener
  Zuordnung fließt der Referenzwert nicht als zusätzlicher Euroabzug ein.

## 0.2.0rc50 - 2026-12-13 (Releasekandidat)

- Jahres-PDF und ZIP berücksichtigen Änderungen an den privaten
  MoonPay-Anschaffungsnachweisen. Ein geänderter Nachweis kann nicht
  unbemerkt mit einem älteren Export oder Berechnungsstand verbunden werden.

## 0.2.0rc49 - 2026-12-13 (Releasekandidat)

- Ein erneuter Solana-Import erhält belegte Helium-Positionen, ihre
  neutralen Gegenbuchungen und die referenzierten Ereignis-IDs.
- Die BMF-Matrix bewertet den belegten Transfer und dessen Lot-Fortführung
  anhand des gebundenen Wallet-FIFO-Laufs.
- Jahres-ZIP-Dateien enthalten je Buchung die im Berechnungslauf
  verwendeten EUR-Bewertungen mit Kurs-, FX- und Gebührenangaben.
- Belegtes, ausdrücklich bestätigtes privates passives Staking kann als
  eigene Einkunftsgruppe bis in die Jahresberichte verfolgt werden.

- Dashboard und Portfolio weisen fehlende, verworfene oder veraltete Kurse aus.
  Aktuelle Marktbeobachtungen werden mit Anbieter- und Abrufzeit separat angezeigt.
- Der manuelle Marktpreisabruf nutzt ein begrenztes HTTP-Budget und speichert
  Beobachtungen ausserhalb des Steuerledgers. Er startet keine Steuerberechnung.

- Historische Kurse für Solana-Tokens berücksichtigen die Original-Mint
  der Haupt-, Gegen- und Gebührenbuchung und prüfen Konflikte über Jahresgrenzen.
- Der aktuelle Portfolio-Kursabruf unterscheidet natives SOL von wSOL.
  Belegte Token nutzen ihre genaue Anbieter-ID. Konflikte aus Originalbuchungen
  oder Änderungen beim Abruf verhindern die Übernahme des betroffenen Preises.

- Für Contract-Preise aus einer individuellen Börsenzuordnung verlangt die
  historische Kursvorschau Originalbelege zu Netzwerk und Contract.
  Sie weist unklare Fälle zur Prüfung aus.

- Kursvorschau und Review erkennen gemeinsam verwendete CoinGecko-IDs für
  unterschiedliche Netzwerk-/Contract-Identitäten auch über Jahresfilter
  hinweg. Abrufe über den exakt belegten Contract bleiben möglich.

- Erfolgreiche synthetische Testläufe können ihre erfassten DuckDB- und
  Prepared-Dateien gezielt entfernen. CI erhält die Dateien fehlgeschlagener
  Tests einschließlich Teardown. JUnit und Auditbelege bleiben erhalten.
- Die Speicherdiagnose kann einen Docker-Download gegen ein angegebenes
  Platz- und Inode-Budget prüfen und Referenzen gestoppter Container ausweisen.
- Bitget-Margin-Finanzexporte benötigen für Text und Datei ein ausgewähltes
  Konto mit passendem Produktbereich. Die Vorschau zeigt diese Voraussetzung.
  Fehlende benannte CSV-Felder zeigen eine Zeilendiagnose. Isolated-Margin-
  Buchungen ohne belegtes Gegenbein bleiben zur Prüfung offen.
- Historische Kursvorschauen und Berichte unterscheiden UTC-Tagesreferenzen,
  belegte Beobachtungszeiten und den separaten FX-Quelltag.
- Die V1-Kursprüfung vergleicht Yahoo-Tageskurse und Frankfurter-
  Wechselkurswerte aus getrennten Originaldateien mit einem gebundenen
  Kandidaten. Der Prüfwert verweist auf beide Original-Hashes. Für den V1-
  Einzeltagsabruf zählt auch die ursprüngliche Frankfurter-Einzeltagsantwort
  mit ihrem tatsächlichen FX-Quelltag.
- Belegte native Tageskurse aus V1 für Bitcoin und Ether können mit
  beiden Originalen über die historische Preisvorschau bestätigt und neu
  berechnet werden. Preis- und FX-Quelltag bleiben als Tagesreferenzen
  nachvollziehbar. Fremde Netzwerke und Contract-Token bleiben zur Prüfung.

- Der Jahres-PDF-Export hält die Datenbanksperre beim Rendern und Aufteilen
  nicht mehr. Ändert sich der Berechnungsstand währenddessen, fordert der
  Export eine neue Vorschau an.
- Der Docker-Restore berücksichtigt bei der Platzprüfung auch die Blöcke
  für neue Unterverzeichnisse.
- Widersprüchliche Netzwerkangaben im Original blockieren die Kurszuordnung
  für Handels-, Gegen- und Gebühren-Token.
- Die Jahresübersicht unterscheidet bereits abgedeckte Kurse von Kursen,
  die zuerst in der Vorschau belegt wurden.
- Der Offlinevergleich bindet explizite V2-Handelsgebühren an ihre
  gespeicherte EUR-Bewertung und weist vergleichbare Jahressummen separat aus.

## 0.2.0rc48 - 2026-12-12 (Releasekandidat)

- Bitget-Dateiimporte weisen mehrdeutige Spaltenüberschriften vor der
  Normalisierung zurück. Die Vorschau zeigt den Strukturfehler an.
- Die V1-FX-Vorschau markiert widersprüchliche, unlesbare und nicht verbuchbare
  Kurswerte zeilenweise. Ein technischer FX-Kandidat braucht ein Quelllabel.
- Alte V1-Tageswerte mit fehlenden Originalbelegen bleiben unverbindliche
  Kandidaten. Der direkte V1-FX-Import bleibt gesperrt.

- Docker-Sicherungen erfassen auch bestehende Installationen mit Vault und ohne
  eingerichteten Connector-Setup-Token. Eine ausdrücklich konfigurierte Tokendatei
  muss vorhanden sein.

- Belegte Binance-Auszahlungen können mit vorhandenen Bitget-Gutschriften aus
  Altimporten verbunden werden. Der Abgleich bindet die Originalzeilen,
  TXID, Netzwerk, Empfänger, Menge, Gebühr und die Auszahlungszeit. Die
  bestehenden Buchungen werden in Salden, Geldfluss und Wallet-FIFO weiterverwendet.

- Historische Kurskorrekturen und KI-Korrekturen erhalten belegte interne
  Binance-zu-Bitget-Transfers samt FIFO-Losen. Die Übernahme prüft die
  gebundenen Originalbelege erneut. Ältere Vorschauen werden neu erstellt.

- Der externe historische DefiLlama-Abruf speichert die tatsächliche UTC-Beobachtungszeit.
  Kurse ohne gültigen Zeitstempel, von anderen UTC-Tagen oder nach dem ersten
  betroffenen Ereignis werden abgewiesen.

- Geprüfte Bitget-Spot-Saldenketten verwenden kontobezogene Kauflose und die
  originale Buchungsreihenfolge bei identischen Zeitstempeln. Beim Verbrauch
  eines unbelegten Anfangsbestands bleibt dessen Anschaffungsbasis offen.

- Der Alt-Docker-Buchungsabgleich prüft die gespeicherte Zuordnung jeder
  FIFO-Steuerzeile zu ihrem Los. Fehlende und widersprüchliche Bezüge bleiben
  auch bei identischen Summen sichtbar.
- Der Abgabeaudit meldet Einzelpositionsdeltas nur für Bereiche mit einem
  verifizierten Detail-CSV. Leere und fehlende Referenzexporte bleiben
  unterscheidbar. Archivierte Derivatezeilen werden im Exportformat eingelesen.
- Die Reward-Einzelpositionen im Abgabeaudit verwenden dieselbe gespeicherte
  FIFO-Bewertung wie die Steuerjahressumme und das Jahres-ZIP.

- Der Helium-Legacy-Import stimmt Gebühren je Zahler und Transaktion über
  Import-Batches hinweg ab. Widersprüchliche Gebührenbelege werden zur Prüfung
  ausgewiesen. Bestätigte Gebührenentscheidungen bleiben beim Replay erhalten.
- Der V1/V2-Portfoliovergleich kennzeichnet einen EUR-Wert bei unvollständiger
  Kursabdeckung als unvergleichbar. Mengen und vollständige Werte bleiben
  vergleichbar.

- Der Helium-Legacy-Import erfasst die im Original ausgewiesene HNT-Gebühr
  ausgehender Zahlungen getrennt vom Transferbetrag. Die Buchungskennung
  bleibt bei erneuter Verarbeitung erhalten.

- Die V1-FX-Cache-Vorschau bindet die angezeigten Kandidaten an eine einheitliche
  SQLite-Lesekopie mit WAL-Stand, den V2-Preisbedarf und die Anbieterzuordnungen.

## 0.2.0rc47 - 2026-12-09 (Releasekandidat)

- Der Offline-Abgleich zweier V2-Datenbanken weist Unterschiede in der
  gespeicherten Haltedauer auch bei gleichen EUR-Beträgen aus.

## 0.2.0rc46 - 2026-12-09 (Releasekandidat)

- Das Jahres-ZIP berücksichtigt beim Zwischenspeichern die Stichtagsdatei
  der verwendeten Datenbank. Wenn sich diese Datei ändert, wird das ZIP auch
  bei einem benutzerdefinierten Datenbankpfad neu erstellt.

## 0.2.0rc45 - 2026-12-09 (Releasekandidat)

- Historische Kursvorschauen aus einem früheren Datenstand werden als Archiv
  angezeigt. Ihre Belege bleiben abrufbar. Die Oberfläche zeigt den aktuellen
  Preisbedarf über eine neue Planung und kennzeichnet gespeicherte Prüfzahlen
  mit dem Stand der Vorschau.

## 0.2.0rc44 - 2026-12-08 (Releasekandidat)

- Kontogebundene Binance- und Bitget-Spot-API-Originale verknüpfen eindeutig
  belegte USDT-Eigentransfers über BSC ohne Transfergebühr. Anschaffungsdatum,
  EUR-Kosten und Ursprungslos werden im Wallet-FIFO weitergeführt.
  Mehrdeutige Zuordnungen und fehlende Lose bleiben als Prüffälle sichtbar.

## 0.2.0rc43 - 2026-12-06 (Releasekandidat)

- Ein Offline-Vergleich ordnet Alt- und Docker-Buchungen über belegte Quellen zu.
  Er stimmt Detailbeträge ab und weist fehlende Bezüge und ungeklärte Deltas aus.
- Der Abgabeaudit bindet Steuerzeilen und FIFO-Ursprungslose an den Steuerlauf.
  Preis- und FX-Belege werden auf Ereignisebene ausgewiesen.
- Gleichzeitig erzeugte identische Audit-Dateien können dieselben verifizierten Bytes verwenden.
- Die Portfolio-Uebersicht zeigt gespeicherten Wert, Kursdeckung und Kursalter
  getrennt. Zukuenftige Kurszeitpunkte loesen einen Pruefhinweis aus.
- Die V1-FX-Cache-Vorschau kennzeichnet unbelegte Anbieter-IDs und Quelltage
  als Prueffaelle.

- Docker-Restores bewahren die konfigurierte HTTP-Host-Freigabeliste im
  privaten Backup-Manifest und melden die kanonische Image-ID.
- Historische Kursvorschauen unterscheiden einzelne Anbieterabrufe mit
  identischen Antwortbytes und halten die vorhandenen Originaldownloads stabil.
- MEXC verwendet eine bekannte Buchungs-ID desselben Kontos nur fuer die
  belegte Buchung und meldet widerspruechliche Altzuordnungen.

- Docker-Backups pruefen den Ziel-Datentraeger vor dem Schreiben auf Platz
  fuer das Archiv und Manifest sowie auf gemeldete freie Inodes.
- Der Docker-Wiederherstellungstest und der Restore pruefen vorab Speicherplatz
  und Dateikapazitaet der tatsaechlich verwendeten Ziel-Dateisysteme. Geteilte
  Laufwerke werden gemeinsam gerechnet.
- Die Installationsanleitung zeigt Quellstand, GitHub-Release-Entwurf und
  oeffentlichen Latest-Eintrag getrennt an.
- Gefuehrte Bitget-Importe ordnen neue Dateien dem gewaehlten Produktkonto
  der Verbindung zu. Isolated Margin fuehrt das Handelspaar als eigenes Konto.
  Eindeutige Financial-Handelsbeine werden gemeinsam gebucht. Fehlende oder
  mehrdeutige Gegenbeine bleiben fachlich offen und die Originalzeilen belegbar.
- Native Bitget-Orderuebersichten und Spot-Ausfuehrungsdateien bleiben Belege
  ohne Bestandswirkung. Bei Spot-Finanzbuchungen kann ein exakter Saldoabgleich
  die Gebuehrenwaehrung beweisen. Cross Margin hat ein eigenes Produktkonto und
  bewahrt seine Originalzeilen zur Pruefung auf. USDT-M-Liquidationen bilden die
  belegten Cash- und Gebuehrenbetraege auf dem zugehoerigen Konto ab.
- Native Bitget-Cross-Margin-Finanzdateien und Orderhistorien werden im
  gefuehrten Import kontogebunden und wiederholbar abgeglichen. Der Abgleich
  nutzt Originalmengen, Zeitpunkte und Salden. Eindeutige Handelsbeine werden
  einmal gebucht. Gebuehren mit belegter Saldenwirkung werden einmal erfasst.
  Unvollstaendige Nachweise bleiben zur Pruefung sichtbar.
- Alte DuckDB-Wartungsskripte pruefen Offline-Kopien und Einzeldateiarchive.
  Die frueheren automatischen Rueckkopien liefern im alten Schreibmodus einen
  eindeutigen Fehlerstatus. Unterstuetzte lesende Vorschauen sind verfuegbar.

## 0.2.0rc42 - 2026-12-02 (Releasekandidat)

- Wallet-FIFO ordnet belegte HNT-Tageslose nach dem ursprünglichen
  Anschaffungszeitpunkt ein, auch wenn ein späterer Claim oder ein weiterer
  interner Transfer sie nach jüngeren Losen ins Zielkonto bringt.

## 0.2.0rc41 - 2026-12-02 (Releasekandidat)

- PDF-Berichte und Jahrespakete können mit offenen Prüfpunkten exportiert
  werden. Der Download-Dialog zeigt die Hinweise, die auch im Bericht stehen.
  Der Abgabestatus wird gesondert ausgewiesen. Jahres-PDFs kennzeichnen
  unberechnete Werte und führen steuerpflichtige sowie steuerfreie FIFO-Zeilen.

- DuckDB-Sitzungen der Anwendung verwenden UTC. Damit behalten Prüf- und
  Freigabeprotokolle auch auf Hosts in `Europe/Berlin` die gleiche Zeit wie
  ihre gebundenen Belege. Bestehende Datensätze und Belege bleiben erhalten.

- Bewertungsansicht und BMF-Matrix prüfen die Aktualität von Stichtagsläufen
  nach derselben Zeitbeleg-Policy. Positive Läufe werden erneut gegen den
  aktuellen Bestand und die Preisprüfung abgeglichen. Fehlerhafte Archive
  blockieren den Nachweis, historische Läufe bleiben abrufbar.
- Neue Kurszeitpunkte werden vor dem Speichern und für Stichtagsvergleiche
  nach UTC normalisiert. Das Ergebnis ist unabhängig von der Host-Zeitzone.

- Docker-Backup lehnt als Unterverzeichnis eingebundene Volumes ab,
  bevor es ein Archiv anlegt. Wiederhergestellte Compose-Pfade
  behalten literale Dollarzeichen in Mount-Zielen und Anwendungspfaden.

- Der gebundene Abschlussstand erfasst auf Wunsch auch 2026. Ein laufendes
  Steuerjahr bleibt für die Vorschau verfügbar. Native Solana-Nachweise
  müssen die zugehörige Buchungsgruppe vollständig abdecken. Referenzierte
  RPC-Originale sind an den Abschlussstand gebunden.

- Gewöhnliche Krypto-Swaps berechnen Veräußerungserlös und
  Anschaffungskosten getrennt. Globale und Wallet-FIFO speichern beide
  Kursseiten mit der versionierten Methode `bmf_split_swap_v1`.
  Fehlende Kurse für die Anschaffungsseite bleiben als Prüfhinweise sichtbar
  und werden bei der fachlichen Jahresfreigabe berücksichtigt.

- Historische EUR-Bewertung pro Transaktion im Reiter Steuerzuordnung mit
  angewandtem Kurspunkt, Originalpreis und FX-Angaben, soweit im Import belegt.
  Kauf, Verkauf, Swap und Gebühren erscheinen mit getrennten Bewertungsrollen.
  Die Nachweise werden atomar mit dem erfolgreichen Steuerlauf gespeichert.

- Entwicklung #52: Teilvergleich in der normalen Jahresansicht bewusst starten,
  exakte Dezimalwerte und unbekannte Referenzdaten sichtbar ausweisen. Downloads
  an den angezeigten aktuellen Bericht binden; geaenderte Eingaben liefern 409.
  JSON- und Markdown-Bytes vor Browserfreigabe pruefen und begrenzt lesen.
  Keine steuerliche Jahresfreigabe, keine neue Preisannahme oder Migration
  produktiver Daten.
- Entwicklung #52: Paketzeitpunkte vor dem Schreiben in UTC-naive
  Registerspalten explizit nach UTC normalisieren. Damit verschiebt eine
  abweichende Serverzeitzone neue Paketregistrierungen nicht. Bestehende
  Registerzeilen und Originalarchive bleiben unveraendert; keine stille
  Altbestandskorrektur.

- Entwicklung #46: Preisbelegformular auch auf HTTP-LAN-Origins bedienbar:
  vorhandenen sicheren Request-ID-Helfer verwenden, SHA-256 ohne WebCrypto
  ueber die fest gepinnte unterstuetzte Bibliothek Noble Hashes 2.4.0 berechnen.
  WebCrypto bleibt bevorzugt. Frontend-CI auf Node 22 wie im Dockerbau;
  keine Aenderung an Backendformeln oder Zugangsschutz.
- Entwicklung #46: Zweistufige menschliche Bestaetigung einer importgebundenen
  Preis-ID mit expliziten Beobachtungs-/Perioden-, Publikations-, FX- und
  Methodenangaben. Zwei Pflichtbestaetigungen, unveraenderliche Vorlage und
  append-only Widerruf; keine Preis-, Ledger-, Steuer- oder Jahresfreigabewriter.
  Stichtags-Gates verwenden nur die bereits ausgewaehlte Preis-ID am exakt
  bestaetigten UTC-Zeitpunkt. Geaenderte Belege, Methode oder Entscheidungen
  entwerten aktuelle Laufnachweise, ohne archivierte Dateien zu aendern.
  Unveroeffentlichter Entwicklungsstand; integrierte Abnahme separat belegen.
- Entwicklung #63: Gespeicherte Preisvorschauen weisen nicht pruefbare Eintraege
  mit unbekannten Metadaten aus, statt sie zu verschlucken. Getrennte Lade-,
  Teilfehler-, Leer- und veraltete Listenstaende; erneutes Lesen bleibt lesend.
- Entwicklung #46: Neu erstellte Preisvorschauen binden konkrete gespeicherte
  Preis-IDs und Fingerprints. Ein begrenzter lesender Reader und die
  Benutzeroberflaeche verknuepfen ausdruecklich uebernommene Preiszeilen mit
  ihren geprueften Originalbytes. Kein Nachtragen alter Archive, keine
  automatische Zeit-/Methodenzulassung; keine Jahresfreigabe.
- Entwicklung #63: Historischen Preis-Uebernahmestatus an das unveraenderte
  Entscheidungsdokument und die lokale Quittung binden. Widerspruch sperrt
  auch den idempotenten Apply; keine stille Reparatur. Die Oberflaeche nimmt
  nach gescheiterter Belegpruefung eine vorherige Erfolgsaussage zurueck.
- Entwicklung #46: Reinen positiven Zulassungsbaustein fuer explizit
  menschlich gepruefte Originalzuordnung implementiert, mit Direkt-EUR,
  USD/FX und dokumentierten Tagesmethoden. 131 unabhaengige Proben plus 15
  unabhaengige Review-Gegenproben als zusaetzliches hashgebundenes CI-Gate.
  Der reine Baustein und seine Referenzproben bleiben unveraendert;
  Anwendungsanbindung und menschliche Methodenbestaetigung sind ein separater
  nachfolgender Entwicklungsschritt, siehe oben.
- Entwicklung #46: Gespeicherte Stichtagsreferenzzeit und belegte Kurs-/FX-Zeit
  getrennt ausweisen. Unbelegte Same-Day-Referenzen und Tokenannahmen geben
  das strenge Stichtags-Gate nicht frei; ungepruefte Kleinstwerte beweisen
  keine Unwesentlichkeit. Echte EUR-Identitaet bleibt zeitlos. Alte Laeufe
  bleiben archiviert, gelten ohne neue Zeitpolicy aber nicht als aktueller
  Freigabenachweis. Positive Nicht-EUR-Belegzulassung weiter offen; kein
  produktiver Methodenwechsel und keine Aenderung steuerlicher Tagesregeln.
- Entwicklung #49: Aktuelle und historische Direktpreisauftraege erhalten
  atomar gebundene Preiszeilen/Checkpoints, getrennte Pipelinephasen und eine
  lesende Statusauskunft. Gleiche Kennungen werden persistent gesperrt; neue
  Kennungen sind bewusste neue Auftraege, keine automatische Recovery.
  Vorhandene historische Vorschau und fachliche Freigaben bleiben getrennt.
- Entwicklung #11/#53: Vorhandenen portablen Backup-/Restore-Operator mit
  nativer Prozess-Lesesperre, Katalog-/Vaultpruefung und eindeutiger
  Ressourcenbereinigung integriert. Synthetischer Docker-Vollrestore in CI
  belegt, echter Betreiberrestore/Rollback und Legacy-Paritaet weiter offen.
## 0.2.0rc40 - 2026-10-30 (Releasekandidat)

- GitHub #22: `Fee Deducted In` wird im Bitget-CSV-Profil nur noch als
  Gebuehrenasset ausgewertet. `Amount (USDT)` wird im synthetischen Importtest
  als USDT-Gegenwert normalisiert. Bestehende Batches und Canonical Events
  werden nicht automatisch erneut importiert oder normalisiert; eine bewusst
  wiederholte Normalisierung kann die korrigierte Profilzuordnung anwenden.
- GitHub #20: Ein synthetischer Cross-Year-FIFO-Test prueft Rohbezug,
  unabhaengige Sollwerte und eine wiederholte Berechnung. Ein Vergleich realer
  Alt- und Docker-Daten ist damit nicht nachgewiesen.
- Keine steuerliche Freigabe oder Reparatur bestehender Importe. Issue #22
  bleibt offen; separate Gebuehrenbuchungen und Trade-Leg-Zuordnung sind damit
  nicht geloest.

## 0.2.0rc39 - 2026-10-30 (Releasekandidat)

- GitHub #30: Eine lesende Hostdiagnose zeigt Dateisystem- und Inodekapazitaet
  sowie aggregierte Docker-Werte. Unvollstaendige Abfragen bleiben Teilstatus;
  gemeldeter Reclaimable-Speicher ist keine Bereinigungsfreigabe. Das Werkzeug
  entfernt keine Dateien, Images oder Volumes.
- GitHub #31: Die Installationsanleitung nennt wieder den aktuellen Release und
  einen passenden Image-Tag. Ein Test prueft diese Angaben auf Versionsdrift.
- GitHub #30: Der Docker-Build trennt gepinnte Runtime-Abhaengigkeiten vom
  Quellcode. Ein Zwei-Build-CI-Test prueft die Layer-Wiederverwendung und
  isolierte Containerpfade; alte Images werden nicht automatisch entfernt.

## 0.2.0rc38 - 2026-10-30 (Releasekandidat)

- GitHub #13: Binance-Spot-CSV/API-Abgleich ist im Historienauftrag als
  ausdrueckliche Einzelentscheidung bedienbar. Die Vorschau zeigt beide
  normalisierten Finanzbelege und bindet stabile Trade-ID, Handelspaar,
  Zeilennummer, Dateihash und Verbindung. Nicht bestaetigte Overlaps sowie
  ungebundene Rohimporte bleiben gesperrt; spaete oder widerrufene
  Entscheidungen aendern keine bereits importierten Ereignisse. Entscheidung,
  CSV-Import und komplette lokale API-Vorschauvorbereitung teilen eine Sperre;
  spaetere Aenderungen machen den Vorschauhash ungueltig. Der Lock gilt nur fuer
  den dokumentierten Einprozessbetrieb; keine Benutzeridentitaet wird durch das
  freie Akteursfeld authentifiziert.
- GitHub #22: Gefuehrte Bitget-Dateiimporte speichern Zeitzone und Produktscope
  als Kontext am Importbatch. Alte Rohbelege bleiben unveraendert und werden als
  nicht verifizierter Legacy-Kontext markiert. Das ordnet Futures, Spot,
  Gebuehren oder Gegenlegs nicht automatisch steuerlich zu. Leerzeichenwerte
  umgehen Pflichtfelder nicht; nichtkanonische Quellen werden normalisiert,
  ungueltige Zeitstempel vor dem Speichern blockiert. Eine ungueltige oder
  unvollstaendige gefuehrte Vorschau verwendet keinen irrefuehrenden UTC+08-
  Fallback und meldet betroffene Zeilen nicht als normalisierbar; die
  Kontoidentitaet bleibt stabil an der Verbindung. Legacy-Rohpfade weisen ihren
  UTC+08-Fallback ausdruecklich als nicht verifiziert aus. Widersprueche zwischen
  Zeitwert, UTC-Spaltenkopf und gewaehlter Exportzeitzone blockieren die Vorschau,
  statt still eine widersprechende Zeit anzuwenden.
- GitHub #22: Gefuehrte Isolated-Margin-Imports blockieren eine nicht numerische
  oder nicht null betragende Gebuehr ohne belegtes Gebuehrenasset. Das ist keine
  automatische Zuordnung separater Gebuehren und schuetzt nicht die alten
  Rohimportpfade ohne Produktscope.
- Schema 3 setzt fuer migrierte und neue Importbatches dieselbe NOT-NULL-Regel.
  Neuere Datenbankschemata werden vor Schemaoperationen abgewiesen. Fuer den
  Rueckweg zu einem aelteren Image bleibt ein Schema-2-Backup erforderlich; ein
  separater lesender Vergleichshelfer prueft isolierte Datenbankkopien.
- Die Aenderungen nehmen keine automatische Datenmigration aus dem nativen
  Bestand, keinen Historienimport und keine Methodenaktivierung vor. Eine
  Containeraktualisierung ist getrennt abzusichern und nachzuweisen.

## 0.2.0rc37 - 2026-10-29 (Releasekandidat)

- GitHub #4: MEXC-XLSX mit mehreren Tabellenblaettern verlangt jetzt eine
  ausdrueckliche Blattwahl. Vorher werden keine Tabellenzeilen als gepruefte
  Importvorschau dargestellt.
- GitHub #10: Regression fuer einen formal gueltigen, aber nicht passenden
  Vault-Schluessel. Der Containerstart muss vor Uvicorn abbrechen und den
  bestehenden Zustand bytegleich erhalten.
- GitHub #13: Der Historienabruf erklaert jetzt, dass eine Kontobindung allein
  keinen CSV/API-Belegabgleich beweist. Ungeklaerte Ueberlappungen bleiben
  gesperrt; Zeit und Betrag werden nicht als automatische Identitaet verwendet.
- GitHub #22: Bitget-CSV toleriert ausschliesslich leere Zusatzfelder hinter
  der Kopfzeile. Nichtleere Zusatzfelder werden mit Zeilenhinweis abgewiesen;
  die Preview-API liefert einen strukturierten Fehler statt HTTP 500. Raw-Zeilen,
  Originalhash und identischer Wiederimport sind regressionsgetestet.
- GitHub #26: Bitget-CSV-Text, Base64-Datei und Importassistent verwenden
  dieselbe Ueberhangvalidierung. Strukturfehler liefern ueber Preview-, Raw-
  und Execute-Routen einen zeilengenauen API-Fehler, auch hinter den ersten
  fuenf Vorschauzeilen. Leere Zusatzfelder bleiben erlaubt; Originalhash und
  bisherige Erkennung von Kopfzeilen unter Exporttiteln bleiben erhalten.
- Keine Legacy-Datenmigration, keine Produktiv-Neuberechnung oder
  Methodenaktivierung. #8, #13, #19, #20 und #22 bleiben teilweise offen.

## 0.2.0rc36 - 2026-10-29 (Releasekandidat)

- GitHub #12: Solana-Ownership-Konfiguration wird beim Speichern und Laden
  strikt typisiert. Fehlende optionale Datei, ungueltiger vorhandener Inhalt
  und nicht lesbarer Bestand sind getrennt; ungueltige Datei blockiert die
  Normalisierung statt unowned TxIDs still zu verwerfen. Audit-Metadaten bleiben
  erhalten, ungueltige Speicherversuche schreiben weder Datei noch Revision.
- GitHub #10: Der Docker-Entrypoint blockiert vor Schreibzugriffen und Uvicorn,
  wenn der Vault-Schluessel fehlt oder vorhandene verschluesselte Secrets damit
  nicht entschluesselt werden koennen. Eine Profil-Erstprovisionierung braucht
  einen ausdruecklichen Einmalschalter; vorhandene Schluessel werden nie ersetzt.
- GitHub #13 (Teilumfang): Binance-Spot-Dateiimporte koennen an eine explizit
  ausgewaehlte Verbindung gebunden werden; die Bindung bleibt am Importbatch.
  Alte ungebundene Batches werden nicht still migriert. Quellenuebergreifender
  CSV/API-Identitaetsabgleich und eine dauerhafte Matchentscheidung sind offen.
- GitHub #14 (Teilumfang): Binance-Earn-Historienservice kann Zugangsdaten einer
  konkreten Verbindung nutzen und faellt in diesem Modus nicht auf globale
  Legacy-Secrets zurueck. Vollstaendige HistoryJob-/Importintegration und
  ausgewiesene Kontenabgrenzung bleiben offen.
- GitHub #15: Manueller, hashgebundener Einzelbelegpfad fuer offene historische
  EUR-Preisbedarfe. EUR direkt oder USD nur mit Original-FX-Beleg und
  bestehender Sieben-Tage-Referenzpolicy; Vorschau isoliert, Apply mit Akteur
  und zwei bestaetigten Schritten. Kein Provider-/KI-Aufruf, kein Default-FX,
  keine Aenderung des bestehenden EUR-CSV-Imports.
- BMF-Methoden-Pruefstaende koennen in der Steuerjahresansicht ausdruecklich
  fuer den Gesamtumfang 2021-2025 erzeugt oder erneuert werden. API und UI
  zeigen Eingangsbindung, Laufstatus und Konflikte; veraltete Eingaben werden
  nicht als aktueller Pruefstand dargestellt. Keine Steuerdatenkorrektur oder
  finale Freigabe.
- GitHub #17: Review-Aufgaben und Ereignisdetails fuehren mit stabiler Ziel-ID,
  Jahres-, Quellen-, Aufgaben- und Rohbelegreferenz in den manuellen
  Korrekturablauf. Veraltete Zielrevisionen werden exakt verglichen und nur
  nach ausdruecklicher Pruefung als neue, verknuepfte Entwuerfe angelegt;
  alte Entwuerfe und Freigaben bleiben unveraendert.
- Der manuelle Modus benoetigt keine Anbieter-/Agentenkonfiguration und startet
  keine Modell- oder externen KI-Aufrufe. Bestehende Patchfelder, Vorschau,
  Belegpruefung und menschliche Freigabegates bleiben unveraendert.
- GitHub #18: Steuerjahresbezogene PDF-Vorschauen koennen ausdruecklich erzeugt,
  im append-only Archiv aufgelistet und samt Manifest/Hashes heruntergeladen
  werden. PDF, Manifest und Jahreszahlen sind an denselben Lauf gebunden; jedes
  Artefakt bleibt als Vorschau ohne finale Abgabefreigabe gekennzeichnet.

- GitHub #4: MEXC Spot Statement und Funding Other koennen nach ausdruecklicher
  Konto-, Exportart- und Zeitbasiszuordnung als beleggebundene XLSX-/CSV-Dateien
  geprueft und importiert werden. Die Exportart wird vor der ersten Pruefung
  je Datei festgelegt; Kontextwechsel verwerfen alte Vorschauen und
  Zeilenentscheidungen. Snapshot-/BONUS- und andere Produktbelege
  erzeugen keine erfundenen Erwerbe oder Gewinne; Airdrop bleibt fachlich offen.
  Dublettenkandidaten erfordern eine begruendete Zuordnung.
- Nichtleere Funding-Statuswerte bleiben ohne belegte Anbietersemantik reine
  Rohbelege/Review statt scheinbar abgeschlossener Bestandsbuchungen.
- Der MEXC-Importassistent verwendet eine einzige, korrekt geschlossene
  Auswahlstruktur fuer Konto, Datei und Pruefung; doppelte Dateieingaben wurden
  entfernt.
- GitHub #9: Der Container-Publish prueft vor und nach dem Push einen
  synthetischen Dateiimport bis zum Jahresbericht und Abgabepaket sowie die
  Persistenz ueber einen Containerneustart. Der Ablauf verwendet ein frisches,
  netzwerkisoliertes Testvolume und keine KI-/Provider-Endpunkte.
- GitHub #22: Die CSV-Vorschau toleriert zusaetzliche leere Endfelder, behaelt
  die geparste Raw-Zeile bei und blockiert nichtleere Felder hinter der
  erkannten Kopfzeile, statt sie still zu verwerfen.

## 0.2.0rc35 - 2026-10-28 (Releasekandidat)

- Der reale GitHub-Releasekatalog enthaelt nach Entpacken etwa 606 KB inklusive
  Asset-Metadaten. Das Seitenlimit steigt begrenzt von 512 KiB auf 1 MiB;
  Gesamtbudget 2 MiB, maximal fuenf Starts, zentrale Quoten und keine
  Transport-Retries bleiben unveraendert. Grosse Antworten werden weiterhin
  begrenzt; keine Umgehung des gemeinsamen HTTP-Transports.
- Regression fuer grosse, gueltige Asset-Metadaten im produktiven Transportpfad.
  Keine Aenderung von Steuerformeln oder Finanzdaten durch die Versionspruefung.

## 0.2.0rc34 - 2026-10-28 (Releasekandidat)

- Uebernimmt die unten dokumentierten rc33-Aenderungen. rc33 wurde nicht
  veroeffentlicht; sein vorhandener Tag bleibt unveraendert erhalten.
- Die isolierte HTTP-Transportprobe verwendet fuer Scope und Limiter dieselbe
  kuenstliche Uhr. Neue Faelle fuer kurze und lange Maschinenlaufzeiten
  verhindern die auf frischen CI-Runnern erkannte Zeitdomaenen-Verwechslung.
  Keine Aenderung der Produktivberechnung oder der Abruflimiter-Regeln.

## 0.2.0rc33 - 2026-10-28 (Nicht veroeffentlichter Kandidat)

- GitHub #2: Bitget-Financial-CSV mit Date, signierten Futures-Gebuehren,
  Funding und neutralen Margin-Aktionen; explizite Nettoexporte ohne doppelten
  Gebuehrenabzug. Generische Derivative-Zeilen erhalten ihre Gebuehrenbeine.
  Alte Ableitungen und widerspruechliche Brutto-/Netto-Normalisierung erzeugen
  Review-Sperren statt einer stillen produktiven Datenkorrektur.
- GitHub #3: Backend-Versionsanzeige und Einrichtung fuer stabile/RC-Releases,
  ausdrueckliches Opt-in, begrenzte GitHub-Abfragen und persistenter lokaler Cache.
  Releasegebundener KI-Updateauftrag mit Zwischenablagefallback und TXT/JSON;
  kein automatisches Deployment und keine erfundenen Commit-/Image-Nachweise.
- Update-Praeferenzen und Metadatencache sind explizit von finanziellen
  Vorschau-Fingerprints ausgenommen; neue Fingerprint-Version erfordert fuer
  bereits gebundene alte Vorschauen eine erneute ausdrueckliche Berechnung.
- GitHub-Issue-Abschlusspruefung: 2722 Unit-Tests bestanden, vier bekannte
  private Belegskips; 52 urspruengliche, 104 erweiterte Referenzen und der
  unveraenderte 15-Fall-Bitget-Reproducer bestanden. Gemeinsamer HTTP-Limiter
  auch fuer GitHub, keine Ausnahme vom bestehenden Architektur-Guard.
  Originalnachweise und Browserbilder unter `docs/audit/2026-10-28/issues/`.
- Historische Ersatzkurse, SQL-Coverage und Ableitungen verwenden denselben
  konservativen Tages-/Zeitvertrag; keine verdeckte Altpreis-Wiederverwendung.
- Private Kalenderjahresfrist in Europe/Berlin fuer Python, SQL, Planung und
  CSV; Archivvergleiche erhalten die urspruenglich gespeicherte Klassifikation.
- Technische Vorschau und finale Jahresfreigabe getrennt; gebundene PDF- und
  Jahrespakete sowie Daten-/Methodenbindung der BMF-Pruefstaende.
- Separat ausgewiesene EUR-Erwerbsgebuehren in der Kostenbasis; ungepruefte
  Nullbasis und nicht vollstaendig modellierte Gebuehren-Token bleiben Review.
- Lesende, jahresabhaengige Freigrenzen-Arithmetik erfordert ausdrueckliche
  Angaben zu anderen privaten Veraeusserungen und erteilt keine Jahresfreigabe.
- Drittassetgebuehren mit eigenem Lotverbrauch, richtungsgebundene historische
  FX-Referenzen sowie beleggebundene Tokenidentitaet und Umstellungen.
- Lesende Lot-Herkunft durch Transfers und Umstellungen einschliesslich
  Zwischenbelegen, Vorjahresurspruengen und konsistenten Review-Sperren.
  Herkunftsdetails bleiben im Steuerjahr einsehbar; keine Sphaerenfreigabe.
- Vorherige Lot-Herkunft-Pruefung: 2629 Unit-Tests bestanden, vier bekannte
  private Belegskips; 52 urspruengliche und 87 zusaetzliche Referenztests
  bestanden. Originalausgaben, Matrix, Diff und Grenzen im Auditordner.
- Isolierte Restore-/Browser-/Referenzpruefungen und verbleibende Grenzen im
  Auditordner. Die urspruenglichen Nachweise bleiben als Entwicklungsnachweise
  unveraendert erhalten. Die Veroeffentlichung dieser Version aktualisiert
  keine Finanzdaten automatisch und aktiviert keine neue produktive
  FIFO-Methode.

## 0.2.0rc32 - 2026-10-28 (Releasekandidat)

- Automatische historische Preissuche mit nahen DefiLlama-Zielzeitpunkten
  und belegtem Native-SOL-Fallback nur fuer native SOL-Bewegungen beziehungsweise
  nachgewiesene native SOL-Gebuehren. Keine globale WSOL-Paritaet, kein
  Symbolraten fuer andere Mints und keine automatische Tokenfreigabe.
- Zeitregeln unveraendert: derselbe UTC-Tag, Quote nicht nach erstem Ereignis,
  hoechstens eine Stunde Abstand zum urspruenglichen Ziel. Tatsaechlicher
  Quote-Zeitpunkt und Originalbelege bleiben erhalten; keine Zukunftsquotes.
- Automatische Fortsetzung ausstehender Preisabschnitte nach ausdruecklicher
  Zustimmung. UI-Gesamtbudget standardmaessig 200 HTTP-Starts, einstellbar bis
  1000; hoechstens 50 je Abschnitt einschliesslich alternativer Suche, Retry
  und FX. Kein automatischer Preisimport, keine Uebernahme der Neuberechnung
  oder steuerliche Entscheidung.
- Legacy-Preiszuordnungen lesen grossgeschriebene Asset-Aliase nicht als
  rekonstruierte Original-Mints. Erhaltene Schreibweise aus einer exakten
  `solana:`-Provider-ID bleibt nutzbar; fehlende Identitaetsbelege bleiben offen.
- Synthetische 20-Tage-Regression fuer den begrenzten Native-SOL-Fallback.
  Gefundene Tagespreise schliessen keine Klassifizierungsfragen.
  Reale Installationszahlen und private
  Diagnoseergebnisse sind keine oeffentlichen Release-Artefakte.

## 0.2.0rc31 - 2026-10-27 (Releasekandidat)

- Historische EUR-Ermittlung fuer alle erkannten Token und Jahre direkt in
  der Anwendung, einschliesslich Transfers, Gegenwaehrungen und Gebuehren.
  Engerer steuerlicher Preisbedarf bleibt als separater Modus erhalten.
- Original-Mint-Pruefung, globale Symbol-/Mint-Konflikte, Spam-Sperren und
  echte Same-Day-Deckung statt Altpreisen aus Vorjahren.
- Begrenzte DefiLlama-Sammelabfragen, historische EZB-Serien und fortsetzbare
  Abschnitte mit kumulativer Vorschau; Listenpagination begrenzt keinen Abruf.
  Anbieterfehler, Budgetwartepositionen und bereits vorhandene Preise bleiben
  getrennt. Statuswiederherstellung loest keine externen Abfragen aus.
- Vollstaendige Jahresdownloads als JSON, Markdown und deterministisches ZIP
  mit CSV, Originalantworten und SHA256; keine privaten Skripte oder KI noetig.
- Preisvorschau rechnet eingefrorene Ereignisse neu, ohne Rohnormalisierung
  oder erneutes Einspielen von Ereigniskorrekturen. Quellgleichheit wird vor
  und nach der Berechnung sowie bei atomarer Uebernahme geprueft.
- CSV-Preisimport uebernimmt alle validierten Zeilen, nicht nur die ersten
  50 Vorschauzeilen. Fehler hinter der Vorschaugrenze sperren weiterhin den
  gesamten Import. Kein automatischer Preisimport oder steuerlicher Entscheid.


## 0.2.0rc30 - 2026-10-27 (Releasekandidat)

- Historischer EUR-Preisworkflow aus rc29 einschliesslich Belegen, isolierter
  Vorschau und ausdruecklicher Uebernahme unveraendert enthalten.
- `create_app` normalisiert einen uebergebenen Datenbankpfad zum DuckDbStore;
  bestehende pfadbasierte Aufrufer bleiben mit dem neuen Preisrouter kompatibel.
- Neue Preis-Mocktests nutzen fuer Scope, Transport und Limiter dieselbe
  kontrollierte Uhr. Andere Runner-Systemlaufzeiten duerfen keine kuenstliche
  Deadlineverletzung erzeugen. Keine fachliche Assertion entfernt.
- rc29 wurde nach sechs CI-Fehlern nicht deployt; sein Tag bleibt unveraendert.
  Der abgebrochene Publisher veroeffentlichte kein rc29-Image.

## 0.2.0rc29 - 2026-10-27 (Releasekandidat)

- Gefuehrter historischer EUR-Preisablauf unter Portfolio -> EUR-Preise ermitteln:
  lokal planen, externe Abfrage bestaetigen, isolierte Vorschau pruefen und
  Preise/Neuberechnung getrennt freigeben. Keine V1-Datenbank erforderlich.
- CoinGecko-EUR-Tagesreferenzen oder DefiLlama-USD-Quotes mit historischen
  EZB-USD/EUR-Kursen ueber Frankfurter v2. Keine spaeteren Kryptoquotes,
  heutigen Ersatzkurse oder pauschale Stablecoin-Paritaet.
- Private hashgebundene Originalantworten und Vorschauen, Belegdownloads,
  idempotente Uebernahme, Datenstand-/Integritaetspruefung und atomare
  Uebernahme der isolierten Berechnung mit menschlichem Freigabeprotokoll.
- Private Preiszuordnungen konfigurierbar; bestehende Anbieter-/IP-Limits
  gelten. Das abschnittsweise HTTP-Budget zaehlt auch FX und Wiederholungen.
- Gespeicherte Historienbelege koennen nach Softwarewechsel ausdruecklich
  lokal neu geprueft werden; kein erneuter Anbieterabruf oder Autoimport.
- Aktuelle Portfolio-Marktpreise bleiben separat; unvollstaendige Historie,
  Tokenzuordnung und offene fachliche Hinweise bleiben pruefpflichtig.

## 0.2.0rc28 - 2026-10-27 (Releasekandidat)

- Alchemy, Helius und eigene Solana-RPC-Anbieter sind unter Abrufsteuerung
  direkt als benannte Limitprofile waehlbar, auch vor der ersten Profilspeicherung.
- Geerbtes Standardprofil und eigenes gespeichertes Anbieterprofil bleiben
  unterscheidbar. Erst ausdrueckliches Speichern erzeugt oder aendert ein Profil.
- Gemeinsames IP-Budget direkt erreichbar; niedrigere gemeinsame Limits bleiben
  wirksam und werden bei der Anbieterbearbeitung erklaert. Kein automatisches
  Anheben von Quoten, kein Reset und kein Start von Anbieterabfragen.
- Alchemy CU/s ausdruecklich von Requests/s getrennt. Die bestehenden lokalen
  Kosten pro Minute sind kein CU/s-Limiter; ein Wert von 500 CU/s wird nicht
  als 500 Requests/s gespeichert. Helius RPC-/DAS-Grenzen nicht vermischen.
- Erweiterte Browserpruefung mit echter isolierter Limits-API: zwei getrennte
  Anbieterprofile, 500 Requests/s als synthetischer Testwert, Persistenz und
  gemeinsam strengeres IP-Profil; schreibgeschuetzte Auswahl bleibt gesperrt.

## 0.2.0rc27 - 2026-10-27 (Releasekandidat)

- Enthaelt Anbieterwahl, gepinnte Solana-Auftraege, Inventar und begrenzte
  Abruf-Restzeitschaetzung aus rc26 unveraendert.
- Neuer HTTP-Mocktest verwendet dieselbe kontrollierte Uhr fuer Limiter und
  Transport. Ein GitHub-Runner mit anderer Systemlaufzeit darf keine kuenstliche
  Deadlineverletzung erzeugen. Keine fachliche Assertion oder Produktquote entfernt.
- rc26 wurde nach dem fehlgeschlagenen CI-Test nicht deployt. Sein Tag bleibt
  unveraendert; rc27 ist der neue Kandidat mit konsistenten Anleitungen und Versionen.

## 0.2.0rc26 - 2026-10-27 (Releasekandidat)

- Explizite Auswahl zwischen oeffentlichem Solana-RPC (Free) und eigenem
  Helius-/Alchemy-/Custom-Zugang (Free/Premium). Auftrag an die gewaehlte
  Anbietereinrichtung gebunden; kein stiller Ersatzanbieter bei Fehlern oder
  Keywechsel. Anbieterwechsel erfordert einen neuen Auftrag.
- Kein Tarifnachweis durch einen API-Key und keine automatische Quotenerhoehung.
  Wirksame gemeinsame IP-, Anbieter- und Methodenlimits bleiben massgeblich.
- Zweiphasiges Solana-Inventar mit privaten hashadressierten Originalseiten
  und dedupliziertem Detailabruf. Abgearbeitete RPC-Listen beweisen keine
  vollstaendige Historie; Retention und geschlossene Tokenkonten bleiben Grenzen.
- Geschaetzte Restzeit nur fuer verfuegbare Transaktionsdetails nach fertigem
  Inventar und mindestens fuenf gemessenen Detailabrufen. Discovery, Pause und
  nachfolgende Vorschauberechnung erhalten keine laufende Restzeitschaetzung.
- Doku, aktive Versionsmetadaten und Packaging-Liste auf rc26 erweitert;
  synthetischer Anbieter-/ETA-Browsercheck samt Artefaktpfad in die CI aufgenommen.
  Verbindliche Pruef-, CI-, Image- und Deploymentbelege gehoeren gesondert in
  den Draft Release; lokale Teilnachweise sind in den Releasehinweisen getrennt.
- Keine Aenderung der Steuer-/FIFO-Regeln oder automatische fachliche Freigabe.

## 0.2.0rc25 - 2026-10-27

- Enthaelt die konfigurierbaren Solana-Abruflimits aus dem nicht produktiv
  ausgerollten rc24-Kandidaten. Dessen 1.818 Unit-Tests und Browserpruefungen
  bestanden; der nachfolgende Dokumentationscheck fand veraltete API-Zeilenverweise.
- API-Endpunktreferenz nach den abschliessenden Review-Korrekturen neu generiert.
  Keine weitere Aenderung der Limiter-, Import-, Preis-, Steuer- oder FIFO-Logik.
- Versionsmetadaten, Installationsvorgaben und Leitfaeden konsistent auf rc25.
  rc24-Tag bleibt unveraendert; der Kandidat wird nicht produktiv verwendet.

## 0.2.0rc24 - 2026-10-27 (nicht produktiv ausgerollter Kandidat)

- Solana-Public-Free-Voreinstellung zentral unter Einrichtung / Abrufsteuerung,
  mit ausdruecklicher Bestaetigung, Quellreferenz, Pruefdatum und Konfliktpruefung.
  Konservative gemeinsame Vorgabe: 3 Requests/s, 30 je 10 Sekunden, 180/min.
- Editierbare rollierende 10-Sekunden-Fenster und einzelne Endpunktprofile
  zusaetzlich zu gemeinsamen IP-, Anbieter-, Minuten-, Burst- und Parallelitaetsbudgets.
- Transport reserviert alle passenden Budgets vor jedem Start einschliesslich
  Wiederholungen; Konfigurationsaenderung behaelt bisherige Starts und Pausen.
- Verstaendliche lokale Wartegruende, neue Einstellungen im Benutzerleitfaden
  und dokumentierte Grenzen bei fremdem IP-Verkehr und nicht gemessenem Bytebudget.
- Speichern startet keine externen Abrufe, Importe, Neuberechnungen oder
  Freigaben. Steuer-/FIFO-Regeln und historische Finanzdaten unveraendert.

## 0.2.0rc23 - 2026-10-27

- Die freizugebende Historienvorschau zeigt normalisierte Ereignisse mit
  UTC-Zeitpunkt, Asset, exakter Menge, Gegenmenge und Gebuehren. Unterschiedliche
  Binance-/Bitget-/Coinbase-/Pionex-Rohspalten erzeugen keine leeren Werte mehr.
- Die Stichprobe gehoert zur hashgebundenen Berechnungsvorschau und ist auf
  zehn neue Ereignisse begrenzt. Reine Dubletten ergeben keine neue Ereignisstichprobe.
- Kauf-/Verkaufstest prueft die sichtbaren Vorschauwerte zusaetzlich zur
  unveraenderten Preisuebernahme und reproduzierbaren Gewinnberechnung.
- Handelspaar-Beispiele unterscheiden Pionex (`BTC_USDT`) von Binance (`BTCUSDT`).
- Keine Aenderung der Steuer-, FIFO- oder Preisberechnungsregeln und keine
  automatische Korrektur historischer Finanzdaten.

## 0.2.0rc22 - 2026-10-27

- Ergaenzender Kauf-/Verkaufstest belegt die atomare Uebernahme abgeleiteter
  Preise in `price_ledger`, den Erhalt vorhandener Originalpreise und ein
  identisches Ergebnis nach erneuter Berechnung. Keine fachliche Codeaenderung
  war fuer diesen zusaetzlichen Nachweis erforderlich.
- Enthaelt den automatischen Quellenimport aus dem nicht produktiv ausgerollten
  rc21-Kandidaten. Dessen GitHub-Frontendpruefung fand einen portabilitaetsbedingten
  Testfehler, keine bestaetigte Finanzdatenabweichung.
- Neuer Browser-Test nutzt Playwrights installierten Browser oder einen
  ausdruecklich uebergebenen Pfad. Kein Zugriff auf ein fremdes `/root`-Verzeichnis
  bei Programmstart; Pruefung auch unter einem unprivilegierten Benutzer.
- Versionsvertraege und Leitfaeden aktualisiert; bestehende Tags bleiben
  unveraendert. Keine historische Datenmigration oder automatische Einordnung.

## 0.2.0rc21 - 2026-10-27

- Automatischer Historienabruf fuer die ausgewaehlte Solana-Wallet oder einzelne
  Boersenverbindung; CSV-/Excel-Import bleibt ein zusaetzlicher Weg.
- Solana-RPC und begrenzte Spot-Historienadapter fuer Binance, Bitget Classic,
  Pionex und Coinbase Advanced mit ausdruecklichen Abdeckungsgrenzen.
- Dauerhafte Jobs mit Seitenfortschritt, Pause, Fortsetzen und Abbruch;
  gemeinsame Abruflimits auch fuer Pagination und Wiederholungen.
- Originalbelege und SHA-256-gebundene Vorschau in privater Berechnungskopie;
  erst getrennt bestaetigter Import und Neuberechnung uebernehmen atomar.
- Konto-/Walletbindung und konfliktpruefende Wiederholung; ueberlappende alte
  CEX-Dateidaten blockieren ohne belegte gemeinsame Identitaet statt Doppelbuchung.
- Unklare erfolgreiche Auszahlungen bleiben mit Originalbeleg und blockierendem
  Review erfasst; keine erfundenen Mengen, Gebuehren, Trades oder Rewards.
- Abbruch bleibt auch bei abgelaufenem Workerfenster wirksam; persistierte
  Abbruch-/Pauseabsicht wird ausserhalb der Kontingent-Sperre nachgelesen.
- Hilfe, Benutzerleitfaden, Inbetriebnahme und API-Vertrag erweitert. Keine
  automatische Aenderung historischer Finanzdaten oder steuerliche Freigabe.

## 0.2.0rc20 - 2026-10-27

- Direkter Solana-Historienimport erkennt bereits gespeicherte Transaktionen
  anhand von Wallet und Signatur auch bei ueberlappenden Abrufseiten. Reine
  Wiederholungen starten keine erneute Normalisierung oder Steuerberechnung.
- Netzwerkgebuehr wird nur dem nachgewiesenen Gebuehrenzahler zugeordnet und
  genau einmal abgezogen. Fehlgeschlagene Transaktionen erzeugen keine Trades.
- Bloesse RPC-Bestandsdifferenzen werden nicht automatisch zu Handel, Einkommen
  oder Rewards. Ungeklaerte Bewegungen sperren den finalen Export zur Pruefung.
- Originalantworten bleiben an den erzeugten Rohzeilen erhalten; exakte Mint-
  Identitaeten werden nicht mehr durch Grossschreibung oder Kuerzung vermischt.
- Fehlende Transaktionsdetails brechen eine Seite vor dem Import ab. Abweichende
  Altbelege und unvollstaendige Vorimporte erfordern Pruefung statt Ueberschreiben.
- Gemeinsame dateibasierte Importsperre verhindert konkurrierende Historienimporte
  derselben Datenbank. Keine automatische Migration historischer Finanzdaten.

## 0.2.0rc19 - 2026-10-26

- Gespeicherte Solana-Bestandspositionen erscheinen auch ohne importierte Historie
  und ohne EUR-Preise unter Quellen / Bestaende, mit Datenstand und Abrufbezug.
- Quellenliste zeigt Positionen und fehlende Bewertungen getrennt von Ereignissen.
  Dashboard fuehrt direkt zum Anbieterbestand; unbekannter Live-Wert ist nicht 0 EUR.
- Neue optionale lesende Felder live_balance und Live-Zusammenfassung. Vollstaendig
  bestaetigte Leerbestaende bleiben von fehlenden oder unbewerteten Daten getrennt.
- Bestehender Erfolgsstand bleibt nach fehlgeschlagenem Versuch sichtbar; keine
  Uebertragung des Profilwallet-Snapshots auf andere Beobachtungsadressen.
- Keine neuen Anbieterabrufe durch die Ansicht, keine Umwandlung von Snapshots
  in Transaktionen, Eigentums-, FIFO- oder Steuerfreigaben.

## 0.2.0rc18 - 2026-10-26

- Enthaelt den Solana-RPC- und Fehlermeldungs-Patch des nicht veroeffentlichten
  rc17-Kandidaten, mit erneut geprueftem Gesamtstand.
- Bestehende Test-Isolationsluecke geschlossen: Docker-Bootstrap-Umgebungsvariablen
  werden in der Fixture zurueckgesetzt und laufen nicht in spaetere CEX-Tests aus.
  Produktiver Vault-Zwang und Verschluesselung bleiben unveraendert.
- rc17-Tag bleibt unveraendert; dessen Release-Entwurf wurde nach fuenf Fehlern
  im lokalen Gesamtlauf zurueckgezogen. Kein produktives rc17-Update.

## 0.2.0rc17 - 2026-10-26 (zurueckgezogener Entwurf)

- Solana-Bestandsabruf verwendet den vorhandenen oeffentlichen oder konfigurierten
  RPC auch ohne Alchemy-Schluessel. Gespeicherte Helius-Zugaenge werden beruecksichtigt.
- Nur vollstaendige RPC-Antworten koennen einen leeren Bestand bestaetigen;
  fehlerhafte Teilantworten ersetzen keinen erfolgreichen historischen Stand.
- RPC-Fehler enthalten keine Zugangsdaten, sensiblen Pfade oder Anbieter-Freitexte.
- Quellen zeigen den konkreten letzten Fehler und einen Einrichtungseinstieg.
  Ohne vorherigen Erfolg wird kein angeblich erhaltener Erfolgsstand behauptet.
- Bestehende Abruflimits, Import-, Quellenfreigabe-, Steuer- und FIFO-Regeln bleiben
  unveraendert. Tests nur mit simulierten Anbietern und synthetischen Daten.

## 0.2.0rc16 - 2026-10-26

- Oeffentliche Solana-Adressen im normalen Quelle-hinzufuegen-Ablauf speichern:
  optionaler Name, Adresse, Zusammenfassung und Speichern. Kein Setup-Passwort
  und keine Signatur fuer diese Adresskonfiguration erforderlich.
- Mehrere Adressen getrennt und persistent; doppelte Eingaben sind idempotent.
  Bestehende Pruefungen werden nicht zurueckgesetzt oder automatisch erneuert.
- Eigene Quellen zeigen auch noch nicht importierte Adressen und bestehende
  private Profilwallets. Unbekannte Werte bleiben unbekannt; keine fiktiven Bestaende.
- Optionaler Eigentumsnachweis bleibt getrennt und unveraendert authentifiziert.
  Keine automatische Quellenregistry-, FIFO- oder Steuerfreigabe.
- Anleitung und API-Vertrag aktualisiert; lokale Host-/Origin-Grenzen und
  Demo-Schreibsperre bleiben wirksam. Keine Schemaaenderung erforderlich.

## 0.2.0rc15 - 2026-10-26

- Geschuetzte lokale Connector-Inbetriebnahme mit zufaelligem Passwort in einer
  privaten Datei, idempotenter Aktivierung und ausdruecklicher Konsolenanzeige.
- Neue Docker-Installationen werden vorbereitet; bestehende Installationen
  werden nicht durch ein Update still freigeschaltet. Vorhandene Keys bleiben erhalten.
- Eigener Bereich Wallet-Eigentumsnachweis unter Einrichtung mit Status,
  lokalen Bootstrap-Befehlen und klarer Trennung vom Boersen-/Wallet-Passwort.
- Konkrete Hilfe statt der pauschalen Connector-Schreibfreigabe-Meldung;
  Passwort vor Challenge erforderlich, Authentifizierungsfehler nachvollziehbar.
- Inbetriebnahme und HTML-/PDF-Benutzerleitfaden ergaenzt. Kein Einrichtungspasswort
  ueber Web-API, URL, Browser-Storage oder Export; keine anonyme Freischaltung.
- Strikte Ed25519-Schluessel- und Signaturpruefung mit PyNaCl/libsodium;
  ungueltige beziehungsweise schwache Punkte werden auch bei alten Challenges abgewiesen.
- Wallet-Signatur, Quellenregistry und steuerliche Freigaben bleiben unveraendert.

## 0.2.0rc14 - 2026-10-26

- API-Einrichtung nach Installation, Datenanbietern, eigenen Verbindungen,
  Abrufsteuerung und KI getrennt; Demo-Modus ausdrücklich schreibgeschützt.
- UUID-basierte Mehrkontenverwaltung mit verschlüsselten Zugangsdaten,
  getrennten Bestands-Snapshots und ausdrücklich bestätigten Test-/Abrufjobs.
- Gemeinsamer persistenter Abrufkoordinator für rollierende Sekunden-/Minutenlimits,
  lokale Endpunktkosten, Parallelität, Pausen, Retries und Gesamtdeadlines.
  Hostlokale Worker teilen atomar dieselben Budgets; kein stiller Fallback.
- Betreiberdeklarierte Tarifobergrenzen, Quellen und tatsächliche Anbieterheader
  getrennt von lokalen Nutzungswerten. Kein automatischer periodischer Sync.
- Secret-Felder maskiert; alte Admin-Schreibwege ebenfalls ohne Klartextfallback.
  Vorhandene Legacy-Zugänge bleiben unverändert lesbar und werden nicht aktiviert.
- Nachprüfung R1: Aufgabenpanel unterscheidet initiales Laden, API-Fehler mit
  Wiederholen und bestätigten Leertreffer. ID-Abfrage bleibt unabhängig von der
  Listenseite; Filter und Rückweg bleiben erhalten. Kontrollierte Verzögerungs-,
  Fehler- und Aufgabenwechseltests im bestehenden Browserlauf ergänzt.
- Review-Nacharbeit: kontobezogene Aufgaben in Quellenliste, Abgleichfilter und
  Quellendetail konsistent verknüpft; Quellen-/Bewertungshinweise bleiben getrennt.
- Direkter Absprung zur betroffenen Konto-/Asset-Ledgeransicht mit Rückweg zur
  Review-Aufgabe; mehrdeutige Zuordnungen werden nicht automatisch entschieden.
- Fester EUR-Referenzwert statt technischem Epochendatum; kompakte Mengen mit
  exaktem aufklappbarem Wert, sprachliche Korrekturen und Testumgebungshinweis.
- Ergänzende F1–F3-Browserprüfung gegen das echte Backend mit isolierter
  synthetischer Datenbank, einschließlich tatsächlichem Testimport und Hashprüfung.
- Eigene Quellen statt Anbieter-Katalog als Einstieg, geführtes Hinzufügen,
  Quellendetail mit Beständen, Transaktionen, Abgleich und Einstellungen.
- Paginierte Transaktionen und Ledger, beleggebundene Details sowie CSV-Export
  mit ausdrücklich gewähltem Umfang. `#flows` und die Flussansichten bleiben erhalten.
- Gemeinsame Filter-, URL-, Lade-/Fehler- und Detailmuster; vertrauliche Suche
  bleibt im Arbeitsspeicher. Dashboard, Review und Jahresberichte aufgeräumt.
- Konservative zentrale Jahresstatusanzeige auf Basis bestehender Fach-Gates;
  Null, unbekannt, leer und laufende Prüfung werden nicht gleichgesetzt.
- Bestätigung externer Abrufe/Neuberechnung, Sperre paralleler zentraler
  Vorgänge, korrekte Kennzeichnung des schreibenden ZIP-Cache-Endpunkts.
- Synthetische Browserabnahme in vier Bildschirmbreiten, isolierte Vorschau
  ohne Betreiberprofil oder externe Verbindungen und dokumentierte Übergabe.
- Keine Änderung der Steuer-/FIFO-/Ownership-Regeln und keine Änderung
  historischer Nutzerdaten. Versionierter Release mit Docker-Image;
  vorhandene Datenvolumes und Vault-Schlüssel bleiben beim Update erhalten.
- Anbieterreferenzen in Docker und Software-ZIP eingeschlossen; der Image-Smoke-Test
  prüft auch Mehrkonten-, Limit- und Anbieterreferenz-Endpunkte einer leeren Installation.
- Grenzen: kein automatischer Sync-Zeitplan, keine Tages-/Monatsabrechnungsbudgets,
  kein eigener persistierter Jobstatus für Anbieterpausen und keine Mehrhost-Koordination.

## 0.2.0rc13 - 2026-10-26

### Benutzerfuehrung und Hilfe

- Zentrale Hilfeseite mit Suche, Bereichsfilter, 13 Arbeitsablaeufen,
  5 haeufigen Fragen und 10 Begriffserklaerungen.
- Bereichshilfe im separaten Tab ohne Verlust ungespeicherter Eingaben;
  alle mitgelieferten HTML-/PDF-Anleitungen an einer Stelle erreichbar.
- Fragezeichen-Tooltips fuer Hover, Tastatur und Touch mit Escape- und
  Aussenklick-Schliessen sowie Positionierung im sichtbaren Bereich.
- Ablaufnavigation von Einrichtung bis Export; mobil kompakt aufklappbar.
- Konkrete Voraussetzungen bei deaktivierten Import- und KI-Aktionen.
- Gespeicherte KI-Verbindung und technische Administration eingeklappt;
  neue Installationen zeigen die erforderliche KI-Einrichtung weiterhin.
- Leeren Expertenwerkzeug-Umschalter entfernt; aktiven Navigationsbereich
  und globalen Auswertungsstatus eindeutiger gekennzeichnet.

### Pruefung und Betrieb

- Reproduzierbarer Browser-Test mit ausschliesslich synthetischen
  API-Antworten fuer Desktop und Mobilgeraete in die CI aufgenommen.
- Release-Ablauf mit Changelog, unveraenderlichen Tags, GitHub-Entwurf,
  Backup, Rollback und produktiver Nachpruefung in AGENTS.md festgehalten.
- Keine Aenderung an steuerlicher Berechnung, API-Fachvertraegen,
  KI-Berechtigungen oder Nutzerdaten. Kein automatischer Modellaufruf.
- Bestehende Build-Warnung zum grossen Frontend-Haupt-Chunk bleibt offen.
  Durchgaengige Verlassenswarnungen fuer alle aelteren Formulare sind
  nicht Bestandteil dieser Version.

## 0.2.0rc12 - 2026-10-25

- Sieben konfigurierbare KI-Fachagenten mit versioniertem Anwendungswissen
  und Modellzuordnung fuer lokale und Cloud-Verbindungen.
- Enthalten ist der mit RC11 getaggte Korrekturgrundstand: ausgewaehlte
  Datenzeilen, isolierte Berechnungsvorschau, menschliche Freigabe,
  atomare Uebernahme, Audit und gesondert freizugebende Ruecknahme.
- Der damalige native DuckDB-Prozessabsturz im ersten CI-Versuch ist im
  RC12-Pruefbericht dokumentiert. Erfolgreiche Wiederholungen sind kein
  Nachweis einer abschliessend behobenen Absturzursache.

Die vorherigen Versionen sind ueber die bestehenden Git-Tags und
GitHub-Releases nachvollziehbar. Bestehende Tags werden nicht ersetzt.
