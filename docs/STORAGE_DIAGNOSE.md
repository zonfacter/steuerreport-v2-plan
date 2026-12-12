# Speicherdiagnose fuer Betreiber

Der lesende Inventarbefehl zeigt freie Dateisystemkapazitaet und die aggregierte Docker-Speichernutzung. Er scannt keine Dateien, gibt keine Pfade, Dateinamen, Container-, Image- oder Volume-Namen aus und fuehrt keine Bereinigung aus.

## Aufruf

Im Repository:

```sh
python3 scripts/storage_inventory_v2.py
```

Weitere Dateisysteme koennen gezielt angegeben werden. Die Pfade werden nur fuer `statvfs` verwendet und nicht ausgegeben:

```sh
python3 scripts/storage_inventory_v2.py --path / --docker-data-path /var/lib/docker
python3 scripts/storage_inventory_v2.py --json --path /workspace
```

`--docker-data-path` muss ein lokaler, fuer den Operator sichtbarer Pfad sein. Bei einem entfernten Docker-Daemon kann ein lokaler Pfad dieselbe Zeichenfolge haben, ohne dessen Speicher zu messen. Die Ausgabe kennzeichnet den Messpunkt nur als `docker_data_path`; sie bestaetigt nicht, dass ein entfernter Daemon denselben Speicher verwendet.

## Ausgabe verstehen

- `free_bytes` ist laut Dateisystem frei; `available_to_unprivileged_bytes` beruecksichtigt reservierte Bloecke und ist fuer normale Prozesse meist die relevantere Kapazitaet.
- Inode-Kapazitaeten werden, soweit das Dateisystem sie meldet, separat angegeben. Speicher- oder Inode-Quotas werden nicht ermittelt.
- Docker wird ausschliesslich mit `docker system df` ohne `--verbose` abgefragt. Es werden Gesamt-/Aktivzaehler sowie Docker-gemeldete Groessen fuer Images, Container, lokale Volumes und Build Cache gezeigt.
- Docker-`reclaimable` ist eine Daemon-Schaetzung aggregierter ungenutzter Ressourcen. Es ist **keine** Freigabe zur Loeschung und prueft weder Backup-/Rollback-Abhaengigkeiten noch Aufbewahrungspflichten.
- `docker system df` kann laut Docker-Dateisysteme von Images, Containern und Volumes durchlaufen und dadurch CPU/I/O beanspruchen. Auf stark ausgelasteten Hosts daher ausserhalb kritischer Lastspitzen ausfuehren; der Client-Timeout ist keine Garantie fuer eine harte Obergrenze des daemonseitigen Aufwands.
- Ein nicht verfuegbarer Docker-Daemon, ein Timeout, ein unbekanntes Ausgabeformat oder ein nicht lesbarer Dateisystem-Messpunkt wird als Teilstatus mit einem datenfreien Fehlercode ausgegeben. Der Prozess endet dann mit Statuscode `1`.

## Grenzen und Sicherheit

Der Befehl ruft weder `docker system prune` noch `docker rm` auf, listet keine einzelnen Docker-Ressourcen und durchsucht keine Test-, Backup- oder Produktivverzeichnisse. Er misst keine Dateigroessen, Datenbankgroessen oder freien Bytes einzelner Volumes. Die Docker-Groessen bleiben in der vom Docker-CLI gelieferten menschenlesbaren Einheit und werden nicht als exakte Dateisystembelegung umgerechnet; gemeinsam genutzte Image-Layer koennen Aggregatwerte beeinflussen.

Vor Backup, Restore, Pull oder Migration sollte der Betreiber den relevanten lokalen Mount explizit mit `--path` beziehungsweise `--docker-data-path` messen. Fuer eine Entfernung ist eine separate, manuelle Pruefung von Identitaet, Nutzung, Sicherung und Rollback-Abhaengigkeit erforderlich. Dieses Werkzeug markiert nichts als sicher loeschbar.

Auch der Status `complete` bedeutet nur, dass alle angefragten Messungen Antworten lieferten. Er ist keine Speicherfreigabe: Der angegebene Docker-Datenpfad wird nicht gegen die Daemon-Konfiguration verifiziert, Quotas bleiben unbekannt.

## Containerreferenzen für die Rückfallplanung

`--docker-dependencies --json` zählt optional Image- und Volume-Referenzen
laufender und gestoppter Container getrennt. Referenzen gestoppter Container
können Rückfallstände sichern. Docker-IDs, Namen und Hostpfade bleiben in der
Ausgabe verborgen. Die Zuordnung ist eine Momentaufnahme. Die Buildcache-Zahlen
stammen weiterhin aus dem aggregierten Docker-Inventar.

## Platzbudget vor Docker-Downloads

Auf dem Linux-Host des lokalen Docker-Daemons lässt sich die Diagnose mit
`--min-docker-free-bytes` als Vorprüfung einsetzen. Das Platzbudget legt der
Betreiber anhand des Downloads und der entpackten Layer fest. Optional prüft
`--min-docker-free-inodes` zusätzlich eine Anzahl freier Inodes. Ein zu knappes
oder unbekanntes Budget liefert einen Fehlerstatus, sodass ein mit `&&`
angeschlossener Download ausbleibt. Die Messung gilt für den bestätigten
Docker-Datenpfad zum Zeitpunkt des Aufrufs.

## Eigene synthetische Pytest-Läufe

Der Testrunner legt pro Aufruf ein neues Verzeichnis mit zufälliger Kennung an.
Er setzt den Pytest-Temporärpfad, den Cache und die temporären
Anwendungspfade auf die Laufzeit des neuen Testlaufs. Er hält das unveränderte
JUnit-Original einschließlich SHA-256 getrennt von den temporären Datenbanken.
Der Kindprozess bekommt das Fixture-Profil sowie eigene Import- und
Konfigurationsordner. Die Umgebung enthält nur eine kleine Liste an
System- und Python-Einstellungen. Installationsvariablen, Anbieterschlüssel
und `PYTEST_ADDOPTS` aus der laufenden Shell werden nicht übernommen.
Der Runner kann die protokollierten Datenbanken nach einem eigenen
erfolgreichen Testlauf bereinigen. Die regulären Backend- und Referenztests
verwenden dazu ihren bisherigen CI-Schalter nach bestandenem Teardown.

```sh
python scripts/test_run_storage_v2.py run --root var/test-runs --prune-passed-dbs -- tests/unit/test_storage_inventory_v2.py -q
python scripts/test_run_storage_v2.py dry-run --root var/test-runs
```

Der Dry-Run unterscheidet erfolgreiche, fehlgeschlagene, unterbrochene und
unvollständige Läufe. Fremde Einträge im Elternordner erscheinen nur als Anzahl.
Die Ausgabe zeigt pro Kandidat eine Kennung, den Zweck und die logische Größe.
Im erzeugten `test-run.json` lassen sich die Kennungen anhand der relativen Pfade
zuordnen. Das lokale Manifest gehört zum Testarbeitsstand.

Kandidaten sind beim Abschluss protokollierte DuckDB-Testdateien sowie
`calculation.prepared` mit DuckDB-Kopf. Seitdem geänderte oder nachträglich
erzeugte Dateien, Verknüpfungen und Pfade für Backups, Rollback, Originale oder
Audit bleiben außen vor. Fehlendes oder geändertes JUnit hält den ganzen Lauf
von der Kandidatenliste fern. Die Ausgabe nennt logische Dateigrößen.
Bei `--prune-passed-dbs` prüft der Runner die protokollierten Dateien seines
gerade abgeschlossenen Laufs unmittelbar vor dem Entfernen. Das Manifest
listet entfernte Kennungen auf und erhält den JUnit-Nachweis. Fehlgeschlagene,
unterbrochene und ältere Läufe bleiben für die Diagnose verfügbar. Tests mit
festen absoluten Pfaden können weiterhin außerhalb der Testlaufzeit schreiben.
