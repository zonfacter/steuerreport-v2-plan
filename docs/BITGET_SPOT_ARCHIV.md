# Älteres Bitget-Spot-Finanzbuch abgleichen

## Den richtigen Weg wählen

Für ein neues Konto genügt der [Importassistent](IMPORTFORMATE.md). Spot und
UTC+08:00 wählen und die beiden Dateien einzeln in beliebiger Reihenfolge
importieren. Das Finanzbuch enthält die Bewegungen. Die Ausführungsdatei
allein erzeugt keinen Bestand. Bei vollständiger Übereinstimmung zählt
jede Ausführung einmal. Eine Abweichung bleibt als Hinweis sichtbar.

Im Finanzbuch bedeutet `Creation timestamp (+8 UTC)` denselben Offset
wie `Timestamp UTC+8 (Created)` bei den Ausführungen. Der Zeitwert
`2025-01-01 03:00:00` entspricht dem 31. Dezember 2024 um 19 Uhr UTC.
Fehlt im Wert ein eigener Offset, muss die gewählte Exportzeitzone zum
Spaltenkopf passen. Ein expliziter Offset muss immer zum Kopf passen.

Beim erneuten Normalisieren eines kontogebundenen Spot-Supportimports
prüft das Programm die Originalzeiten beider Dateien desselben Kontos.
Es berichtigt abweichende Zeiten auch bei Ein- und Auszahlungen. IDs und
Originaldateien bleiben erhalten. Manuelle Korrekturen werden nicht
überschrieben. Widerspricht bereits die Ausgangszeit einer manuellen
Handelskorrektur dem Beleg, bricht der Abgleich der Beleggruppe ab.
Nach einer Berichtigung die betroffenen Jahre und Folgejahre neu berechnen
und mit den bisherigen Berichten vergleichen.

Der folgende Betriebsablauf gilt nur für ein bereits importiertes
**Spot-Finanzbuch ohne zugeordneten Zugang**, dessen frühere Ableitung
USDT-Anzeigewerte als Transaktionsmengen verwendete. Er ordnet das Konto
keinem neuen Zugang zu. Für diesen Weg sind die unveränderten Dateien
`Spot Financial Record.csv` und `Spot Trading History.csv` aus demselben
Supportexport erforderlich. Das Finanzbuch muss mit genau einem gespeicherten
Originalimport einschließlich Datei-Hash und aller Rohzeilen übereinstimmen.
Geprüft werden ausschließlich belegte Spot-Ausführungen gegen USDT.

## Was die Prüfung belegt

- Die Kontonummer muss in allen Zeilen übereinstimmen. Zeilennummern,
  Uhrzeiten, beide Mengen, Ausführungspreis und Gebühren werden geprüft.
- Für jede Kontosekunde müssen die erwarteten signierten Zu- und Abgänge
  mit der vollständigen Gruppe im Finanzbuch übereinstimmen. Mehrfach
  auftretende identische Beträge werden entsprechend ihrer Anzahl gezählt.
  Der Kurs jeder Ausführung bleibt erhalten. Bei einem Kauf und einem Verkauf
  desselben Paars bleibt auch die Kurswährung gleich. Für ein gegen USDT
  gehandeltes Token belegt die Ausführung den Tokenpreis in USDT. Der
  historische EUR-Kurs bleibt mit seiner eigenen Quelle nachvollziehbar.
- Ist die Verkaufsmenge mehrfach vorhanden, kann nur ein eindeutig passender
  Zugang als Bezug dienen. Der bisherige doppelte Effekt entfällt. Fehlt
  ein eindeutiger Bezug, endet der Abgleich vor der Übernahme.
- Die Zuordnung verändert keine Ein- oder Auszahlungen. Abweichende manuelle
  Korrekturen bei den betroffenen Handelszeilen verhindern eine Übernahme.
  Ein bestätigter Gebührenabgang legt keine steuerliche Kostenrolle fest.

## Nur auf einer getrennten Wiederherstellung ausführen

Zuerst [Daten, Vault, Konfiguration und Image sichern und isoliert
wiederherstellen](DOCKER_BACKUP_RESTORE.md). Das dafür erzeugte lokale
Kopie-Volume darf keinem Container mehr zugeordnet sein. Das Betriebsvolume
und das einzige Sicherungsexemplar dürfen hier niemals verwendet werden.
Das Werkzeug benötigt Platz für eine Arbeitsdatenbank und die
Korrekturvorschau. Die Ausgaben mit Prüfsummen und Beträgen bleiben privat.

Unter Bash die Variablen `IMAGE` mit der geprüften lokalen Image-ID,
`KOPIE` mit dem Namen des getrennten Wiederherstellungsvolumes und
`BELEGE` mit dem absoluten Ordnerpfad der zwei lesbaren Originale setzen.
Die Funktion prüft vor jedem Aufruf die lokale Kopie. Nur die beiden
Originale werden zusätzlich schreibgeschützt eingebunden.

```bash
pruefe_bitget_spotkopie() {
    : "${IMAGE:?Image-ID fehlt}" "${KOPIE:?Kopie fehlt}" "${BELEGE:?Belegordner fehlt}"
    docker image inspect "$IMAGE" >/dev/null || return 1
    docker volume inspect "$KOPIE" >/dev/null || return 1
    local container
    container=$(docker ps --all --quiet --filter "volume=$KOPIE") || return 1
    test -z "$container" || return 1
    docker run --rm --pull=never --network=none --read-only --no-healthcheck \
        --log-driver=none --cap-drop=ALL --security-opt=no-new-privileges \
        --tmpfs /tmp:rw,size=768m,mode=1777 \
        --mount "type=volume,source=$KOPIE,target=/state" \
        --mount "type=bind,source=$BELEGE/Spot Financial Record.csv,target=/evidence/Spot Financial Record.csv,readonly" \
        --mount "type=bind,source=$BELEGE/Spot Trading History.csv,target=/evidence/Spot Trading History.csv,readonly" \
        --entrypoint python "$IMAGE" -B -m steuerreport_v2.bitget_spot_archive "$@"
}
pruefe_bitget_spotkopie --simulate
```

Der Aufruf ohne Parameter liefert nur den Plan. `--simulate` rechnet in
einer temporären Arbeitsdatei und verwirft sie. `years` enthält die
Differenzen zur Ausgangsrechnung für die betroffenen Jahre. `gain_loss`
und `tax_free_gain_loss` sind unterschiedliche Ergebnisgrößen. Weder sie
noch die Gebührenbeträge geben die zu zahlende Steuer an. Bei einer
unerwarteten Änderung der Zahl fehlender Anschaffungen die Einzelbelege
vor einer Entscheidung prüfen.

## Übernahme in die Kopie und Rückweg

Nach Prüfung aller Auswirkungen kann die ausgewiesene `plan_sha256` als
Variable `PLAN` für genau diese Kopie gesetzt werden.

```bash
pruefe_bitget_spotkopie --apply-plan "${PLAN:?Geprüfter Plan fehlt}"
pruefe_bitget_spotkopie
```

Das Werkzeug verwendet den bestehenden lokalen Korrekturablauf, ohne
einen KI-Anbieter aufzurufen. Die Verarbeitung erfolgt in einer zweiten
Arbeitsdatei. Vor dem Austausch werden die Belege und der unveränderte
Ausgangsstand erneut geprüft. Bei Erfolg liegen die Originale unter
`/state/data/bitget_spot_evidence/` mit ihrem SHA-256-Wert im Dateinamen.
Das Protokoll enthält je Änderung den Bezug zu beiden Originalen.
Bei verändertem Datenstand, einer Kollision oder einem Fehler die
Ursache prüfen und einen neuen Plan erzeugen.

Nach erfolgreicher Übernahme muss die zweite Prüfung `pending = 0` melden.
Ereignis-IDs, Salden, FIFO, Gebühren, Abschlussstand, PDF und ZIP für alle
betroffenen Jahre auf der getrennten Kopie prüfen. Alte Abgabearchive
bleiben bestehen. Eine Umschaltung auf diese Kopie ist eine gesonderte
Betriebsentscheidung. Bis dahin bleibt der bisherige Stand aktiv.
