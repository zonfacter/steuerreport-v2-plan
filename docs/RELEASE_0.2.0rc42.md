# Steuerreport V2 0.2.0rc42

Wallet-FIFO übernimmt bei belegten HNT-Tagesrewards das ursprüngliche
Anschaffungsdatum über interne Transfers hinweg. Ein später beanspruchtes
älteres Los erhält im Zielkonto Vorrang vor jüngeren Losen. Dadurch kann sich
bei einem späteren Verkauf ändern, welches Los mit seinen Anschaffungskosten
und seiner Haltedauer herangezogen wird.

Die Änderung ist auf den hinterlegten Herkunftsnachweis für die
HNT-Tagesrewards des ersten Halbjahrs 2025 begrenzt. Bestehende
Berechnungsläufe werden beim Update nicht verändert.

Ein synthetischer Test prüft Claims in anderer Reihenfolge als die Entstehung
der Rewards, einen weiteren Transfer und den anschließenden Teilverkauf.
