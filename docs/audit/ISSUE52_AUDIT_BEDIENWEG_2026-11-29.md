# #52: Bedienbarer Teilvergleich und gebundene Auditdownloads

Stand: 29.11.2026. Isolierte lokale Entwicklung, kein produktiver Containerwechsel.

## Ausgangspunkt und Integration

Dieser Arbeitsstand basiert auf Commit
`211bf5ddacb4fdeb84a7e169424b48afbd6cf5d0` des Zweigs
`codex/issue52-audit-integrity-20261115` (PR #67). Er enthaelt dessen noch
gestapelte Entwicklungsarbeiten. Er darf nicht als unabhaengiger Patch direkt
auf den aelteren `main` angewandt werden. Lokaler Arbeitszweig:
`codex/migration-details-20261129`.

Der vorhandene Auditservice konnte bereits einen partiellen Vergleich erzeugen.
Die normale Jahresansicht bot dafuer keinen direkten Bedienweg. Ein spaeterer
Dateiaufruf konnte zudem einen inzwischen anderen aktuellen Bericht liefern.

## Verhalten

- In der Standardansicht eines Steuerjahrs startet **Detailvergleich erstellen**
  bewusst die bestehende Auswertung. Dabei entstehen lokale Auditdateien;
  Finanzdaten und fachliche Entscheidungen werden nicht geaendert.
- Sechs Aggregatbereiche, Einzelpositionsdeltas, Ursachen, Lotbezug und offene
  Pruefpunkte bleiben nachvollziehbar. Exakte Dezimalstrings werden neben der
  Geldanzeige angezeigt. Unbekannt ist kein Nullbetrag. Deltas haben 20 Zeilen
  je Seite; breite Tabellen scrollen innerhalb der Ansicht.
- Der Teilumfang und die fehlende Jahresfreigabe bleiben sichtbar, auch bei
  rechnerisch erklaerten Aggregatdifferenzen oder fehlenden Deltas.
- JSON und Markdown werden mit `expected_report_id` angefordert. Der Server
  prueft einen frischen konsistenten Lesestand vor der Archivmaterialisierung.
  Abweichungen liefern 409 mit `detail.code=filing_audit_report_changed`.
- Die beim Anzeigen gelieferten Bericht-ID und JSON-Bytehash sowie der
  Markdownhash binden die Downloads an den angezeigten Stand. Geaenderte Bytes,
  fehlende Bindung oder nicht lesbare Antworten sperren die Bereitstellung.
  Das bestaetigt keinen tatsaechlich abgeschlossenen lokalen Speichervorgang.
- Refresh und Jahreswechsel entwerten laufende bzw. alte Anzeigen. Antworten
  werden kumulativ auf 64 MiB begrenzt; Uebergroesse und Abbruch werden vor
  Freigabe verworfen. Die Grenze umfasst dekomprimierte gelesene Bytes.
- Bestehende Dateiaufrufe ohne Bindungsparameter bleiben verfuegbar.

Die Bindung beschreibt den beim Serverread ermittelten Snapshot. Eine danach
erfolgende neue Buchung kann diesen Snapshot nicht rueckwirkend aktualisieren.
Die Hashpruefung deckt Widersprueche auf; sie ist keine externe Signatur oder
Absicherung gegen einen Administrator, der Software und saemtliche Belege ersetzt.

## Pruefung und Nachweise

Die neue Datei `tests/unit/test_filing_audit_download_binding.py` prueft mit
synthetischen echten DuckDB-/Archivdaten frische und veraltete Bindungen,
ungueltige IDs, unveraenderte DB-/Archivbytes, Kaltstart, Manipulation sowie
CORS-Header. Der eigenstaendige UI-Checker
`scripts/check_filing_audit_panel_v2.cjs` prueft Parser und begrenzten Reader
mit 23 Faellen am echten gebuendelten Modul und ist im Frontend-CI eingebunden.

Ausgefuehrt nach der Zeitkorrektur: 141 Audit-/Download-/Archivbindungsproben
und neun unabhaengige Paketzeitproben unter Linux/Python 3.12.3 erfolgreich,
ohne Fehler oder Skips. Darin enthalten sind die 28 neuen Downloadbindungsfaelle
und die 35 vorhandenen hashgebundenen Audit-Gegenproben. Zusaetzlich bestanden
23 UI-Parser-/Streamproben, zehn vorhandene Dashboardproben,
Workspace-Zustandspruefung und der Frontend-Produktionsbuild unter Node 24.16.
Ruff 0.15.11 fuer `src tests scripts`, `pip check`, private Standarddatenpruefung
und beide Vertragsdriftpruefungen waren erfolgreich. Der Node-22-CI-Lauf und
die gesamte Backend-Suite wurden lokal nicht ausgefuehrt. Bestehende Hinweise
zu Starlette-TestClient, React-SSR-LayoutEffects und der Bundlegroesse bleiben.

Die 52 unveraenderten Original-Abnahmefaelle bestanden in einem eigenen Prozess.
Separat bestanden 44 Gebuehren-/Endpointreferenzproben. Somit bestanden 246
gezielt ausgewaehlte Pythonfaelle und 33 Nodeproben. Ein vorheriger gemischter
Aufruf wurde verworfen: Die Originalsuite installiert beim Import globale
Netzwerk-/DB-Isolierung und darf deshalb nicht mit normalen Unitproben im
selben Prozess gesammelt werden. Die abschliessenden getrennten Laeufe ersetzen
diesen nicht aussagekraeftigen Versuch. Ergebniszusammenfassung und Hashes
stehen in `docs/audit/2026-11-29/validation-summary.json`; originale JUnit-Dateien
liegen lokal unter `var/` und im separaten Uebergabepaket.

Reproduktion mit gelockten Pythonabhaengigkeiten unter Linux und `npm ci` im
Frontend. Die Originalsuite zwingend als separaten Aufruf ausfuehren:

```bash
python scripts/check_reference_baseline_v2.py
python scripts/check_reference_baseline_v2.py --audit-probes
python -m pytest docs/audit/2026-10-28/acceptance_tests.py -q
python -m pytest tests/unit/test_tax_filing_audit*.py tests/unit/test_filing_audit_download_binding.py tests/unit/test_tax_filing_archive_binding.py -q
python -m pytest tests/unit/test_filing_snapshot_timestamp_timezone.py -q
python -m pytest tests/unit/test_g04_fee_accounting.py tests/unit/test_api_endpoint_reference_generator.py -q
node scripts/check_filing_audit_panel_v2.cjs
node scripts/check_workspace_state_v2.cjs
python scripts/export_openapi_v2.py --check
python scripts/generate_api_endpoint_reference_v2.py --check
```

Build und Dashboardproben laufen aus `frontend`: `npm run build` und
`node tests/run-dashboard-tests.mjs`. Die optionale Browserfixture wird aus
dem Repo mit `node tests/browser/filing_audit_fixture.cjs` gestartet und bindet
ausschliesslich Loopback auf Port 18765.

Die isolierte Browserfixture `tests/browser/filing_audit_fixture.cjs` verwendet
ausschliesslich synthetische Reports. Beobachtet wurden erfolgreicher JSON-
Bereitstellungspfad, Paginierung, fehlende Referenz, falsches Jahr,
Anfragefehler, verspaetete Antwort nach Jahreswechsel, Refresh sowie gesperrte
Downloads bei geaenderten JSON-/Markdownbytes, 409, falschem Header und
Uebergroesse. Bei 390 und 1280 Pixeln entstand kein horizontaler Seitenoverflow;
die Tabellen blieben intern scrollbar. Dies prueft den echten React-Baustein
isoliert, nicht die produktive Gesamtanwendung oder reale Finanzdaten.

Im Quellreview wurden zunaechst zwei Luecken gefunden und geschlossen:
Metadatenvergleich allein bindet keine JSON-Dateibytes; ein Groessencheck erst
nach `arrayBuffer()` begrenzt den Lesevorgang nicht. Der erneute unabhaengige
Quellreview fand im betrachteten Diff keinen weiteren konkreten Blocker.

Beim Windows-Checkout wurden die hashgebundenen Originalproben durch
`core.autocrlf=true` in CRLF umgeschrieben. Der Hashschutz erkannte dies korrekt.
Die Dateien werden bytegleich aus dem Basiscommit wiederhergestellt, ohne
Erwartungswerte oder Hashpins anzupassen. Explizite `-text`-Regeln sichern
ihre Originalbytes auch bei kuenftigen Windows-Checkouts.

Eine bestehende Auditprobe deckte zudem einen echten Zeitfehler auf: Beim
Schreiben eines offsetbehafteten Paketzeitpunkts in die UTC-naive
DuckDB-`TIMESTAMP`-Spalte wurde die Sessionzeitzone wirksam. Unter Europe/Berlin
wurde dadurch 10:31 UTC faelschlich als 12:31 UTC zurueckgelesen und als
14:31 Berlin angezeigt. Neue Registrierungen normalisieren diesen Parameter
vor dem Schreiben explizit nach UTC ohne Offset. Bestehende Registerzeilen
und archivierte Pakete werden nicht automatisch korrigiert. Eine moegliche
Altbestandskorrektur braucht einen eigenen, gegen Originalmanifestbytes
belegten Migrationspfad; keine pauschale Zwei-Stunden-Korrektur anwenden.

## Offene Arbeit bis zur fachlichen und produktiven Gesamtfreigabe

1. Vollstaendigen versionierten Detailvertrag fuer Ereignisse, Ursprungslots,
   Steuerzeilen und tatsaechlich verwendete Preis-/FX-IDs implementieren. Ein
   verfuegbarer Preis ist kein Nachweis, dass genau dieser Preis verbraucht wurde.
2. Historische EUR-Bewertung einschliesslich Swaps, Kauf, Verkauf und Gebuehren
   mit unabhaengigen Erwartungswerten und dokumentierten Methoden nachweisen.
   Die hier ergaenzte Anzeige aendert keine Steuerformel oder Preiszulassung.
3. Mit einem gesicherten echten Legacy- und Docker-Datenstand Mengen,
   Ereignisidentitaet, Lotherkunft und EUR-Ergebnisse vergleichen. Technische
   Erreichbarkeit oder gleiche sechs Summen ersetzen diese Paritaet nicht.
4. Erst danach produktiven Stand, vollstaendige CI, Imagebau, Backup,
   Wiederherstellung und Rollback nach den Projektregeln abnehmen.

Diese Umsetzung bescheinigt keine allgemeine BMF-Konformitaet. Der produktive
Host und seine Konten, Secrets, Anbieterlimits und Originalbelege wurden nicht
veraendert. Die offenen Teilvergleiche bleiben offen und werden nicht als
erledigte Docker-Migration ausgegeben.
