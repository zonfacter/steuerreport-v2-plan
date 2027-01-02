# Steuerreport V2

Der Quellstand in `main` trägt Version 0.2.0rc62, den aktuellen Releasekandidaten.
Steuerreport erstellt nachvollziehbare Krypto-Steuer-, FIFO-, Portfolio- und
Belegauswertungen mit DuckDB, FastAPI und React/TypeScript.

[Changelog](CHANGELOG.md) · [Release-Hinweise 0.2.0rc62](docs/RELEASE_0.2.0rc62.md) ·
[Inbetriebnahme](docs/INBETRIEBNAHME.md) ·
[Crypto.com-Belegimport](docs/CRYPTO_COM_BELEGE.md) ·
[Bedienung und Nachweise](docs/PRODUKTABNAHME.md) ·
[Marktpreise und Tagesabruf](docs/MARKTPREISE_TAGESABRUF.md) ·
[Speicherdiagnose](docs/STORAGE_DIAGNOSE.md) ·
[GitHub Releases](https://github.com/zonfacter/steuerreport-v2-plan/releases) ·
[Containerpaket](https://github.com/zonfacter/steuerreport-v2-plan/pkgs/container/steuerreport-v2)

## Welchen Stand verwende ich?

| Bezug | Stand | Verwendung |
| --- | --- | --- |
| Quellstand und Release-Hinweise | `0.2.0rc62`, Releasekandidat | Aus `main` bauen oder den veröffentlichten Stand im [Release-Verzeichnis](https://github.com/zonfacter/steuerreport-v2-plan/releases) prüfen. |
| Öffentliches GitHub-Label **Latest** | [`v0.2.0rc47`](https://github.com/zonfacter/steuerreport-v2-plan/releases/tag/v0.2.0rc47) | Veröffentlichter Releasekandidat für bestehende Nutzer des Latest-Links. Die Versionskennung `rc` kennzeichnet seinen Reifegrad. |
| Veröffentlichte Vorabversionen | [GitHub Releases](https://github.com/zonfacter/steuerreport-v2-plan/releases) | Die Release-Liste zeigt die verfügbaren Vorabversionen und ihre Versionshinweise. |

Bei einer Docker-Installation die gewünschte Version oder den Image-Digest
ausdrücklich auswählen. GitHubs Release-Label **Latest** und der Container-Tag
`latest` werden separat veröffentlicht. [GitHub-Dokumentation zu Releases](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)

Issue #4: nativer MEXC-Dateiimport mit Konto-/Exportartzuordnung und
begruendeter Belegverknuepfung. [Umfang und Grenzen](docs/MEXC_IMPORT.md).
Der Releaseworkflow baut das Image und prüft seinen Digest. Ein
Produktivupdate setzt eine konsistente Sicherung und einen Starttest voraus.

## Docker-Installation

### Fertiges Image aus GHCR

Registry: `ghcr.io/zonfacter/steuerreport-v2`. Das Containerpaket ist jetzt
oeffentlich; zum Herunterladen ist keine Anmeldung erforderlich. Bei einer
eigenen privaten Paketbereitstellung ein GitHub Personal Access Token (classic) mit
`read:packages` verwenden. Token nur lokal beim Docker-Login eingeben,
nicht in Dateien dieses Repositorys oder in Chats hinterlegen.

Der Pull setzt voraus, dass rc62 durch den separaten Releaseworkflow gebaut
und veröffentlicht wurde. Die Inbetriebnahme beschreibt den Download mit
Speichervorprüfung für `docker pull ghcr.io/zonfacter/steuerreport-v2:0.2.0rc62`.
[Inbetriebnahme](docs/INBETRIEBNAHME.md#installation-starten)

Die GHCR-Compose-Datei baut nicht selbst. Mit
`docker compose -f compose.ghcr.yml pull` wird die konfigurierte Version
gezogen. `STEUERREPORT_IMAGE` kann stattdessen eine andere ausdrueckliche
Version oder eine feste `ghcr.io/...@sha256:...`-Referenz setzen.
Die zusaetzliche Kennung `sha-<vollstaendiger Release-Commit>` bezeichnet
denselben veroeffentlichten Quellstand. Vorabversionen erhalten kein `latest`.
Aktuell wird `linux/amd64` gebaut und geprueft, nicht ARM64.

### Lokal aus dem Quellstand bauen

```bash
docker compose up -d --build
```

Danach http://127.0.0.1:8010 oeffnen und **Einrichtung** oeffnen:
Installation, Datenanbieter, eigene Verbindungen, Abrufsteuerung und KI.
Ist der Port belegt: `STEUERREPORT_PORT=18010 docker
compose up -d --build`. Das Image enthaelt keine Betreiberkonten,
Originalimporte oder Zugangsdaten. Neue Installationen starten leer.

### Solana-Adresse einrichten

Unter **Quellen & Wallets > Quelle hinzufuegen > Solana Wallet** die Eingabeart
**Oeffentliche Adresse speichern** verwenden. Optional Name und oeffentliche
Adresse eingeben, Zusammenfassung pruefen und **Adresse speichern** waehlen.
Keine Signatur, kein Setup-Token und kein Private Key erforderlich. Mehrere
Adressen bleiben getrennt; erneutes Speichern erzeugt keine doppelte Quelle.
Die Adresse liegt nur im privaten Datenvolume. Historienimport, Bestandsabruf,
Eigentumsnachweis und steuerliche Aktivierung sind davon getrennt.

Beim Historienabruf ausdruecklich **Oeffentlicher RPC (Free)** oder einen
eingerichteten eigenen Helius-/Alchemy-/Custom-RPC waehlen. Eigene Zugaenge
koennen Free oder Premium sein; ein Key ist kein Tarifnachweis und erhoeht
keine lokalen Quoten. Der Auftrag bleibt an seine Anbietereinrichtung gebunden.
Restzeitangaben betreffen nur verbleibende verfuegbare Transaktionsdetails nach
abgeschlossenem Inventar und ausreichender Messung, nicht die Gesamtbearbeitung.
Bedienung und Grenzen: [Automatischer Quellenimport](docs/AUTOMATISCHER_QUELLENIMPORT.md).

### Optionaler Eigentumsnachweis

Unter **Einrichtung > Wallet-Eigentumsnachweis** stehen Status und lokale
Bootstrap-Befehle. Neue Docker-Installationen bereiten ein privates zufaelliges
Connector-Einrichtungspasswort vor. Bestehende Installationen werden durch ein
Update nicht automatisch freigeschaltet. Fuer sie bewusst in der Betreiberkonsole:

```sh
docker compose -f compose.ghcr.yml exec steuerreport python -m steuerreport_v2.connector_setup init
docker compose -f compose.ghcr.yml exec steuerreport python -m steuerreport_v2.connector_setup show-token
```

Die zweite Aktion zeigt das Passwort nur in einer privaten interaktiven Konsole.
Es wird nie von der Web-API zurueckgegeben. Unter **Quellen & Wallets > Quelle
hinzufuegen > Solana-Wallet > Optional: Eigentum per Signatur nachweisen** in das maskierte Feld **Connector-Setup-Token**
einfuegen. Wallet-Nachricht signieren und den vorhandenen Signaturnachweis pruefen;
keine Seed-Phrase, Wallet-Private-Keys oder Boersen-Handelsrechte anfordern.
Details, native/manuelle Installation und Fehlerhilfe: [Inbetriebnahme](docs/INBETRIEBNAHME.md).

DuckDB, private Konfigurationen, Importe, Artefakte und der automatisch
erzeugte Verschluesselungsschluessel liegen ausschliesslich im separaten
Volume `steuerreport-data`. Das Image laeuft ohne Root, mit schreibgeschuetztem
Software-Dateisystem und nur einem API-Worker. Die Portfreigabe ist auf
127.0.0.1 begrenzt. Keine direkte Internetfreigabe; fuer Fernzugriff ist ein
authentifiziertes TLS-Gateway oder VPN erforderlich.
Bei bestehender Datenbank und fehlendem Vault-Schluessel startet der Container
nicht mit einem Ersatzschluessel. Den zur Sicherung passenden Originalschluessel
wiederherstellen; Details und die eng begrenzte Profil-Erstbereitstellung stehen
in [Inbetriebnahme](docs/INBETRIEBNAHME.md#wiederherstellung-des-secret-vault-schluessels).
Eine gepflegte Docker-Version verwenden: Bei Docker vor 28.0.0 koennen
localhost-Portfreigaben unter Umstaenden aus demselben Layer-2-Netz
erreichbar sein. Details: https://docs.docker.com/engine/network/port-publishing/

Konto-/Dateieinstellungen und private Quellenkonfigurationen werden ueber
die Settingsseite gespeichert; sie ersetzen keine Belege oder fachlichen
Freigaben und starten keine steuerliche Neuberechnung. Weil die bestehenden
Services diese Werte beim Start laden, ist anschliessend
`docker compose restart` erforderlich. Die Seite zeigt diesen Zustand an.
Provider-Keys (Solscan, Alchemy, Jupiter, Helius) und CEX-Credentials sind bereits
ohne Neustart nutzbar. Provider-Keys werden nicht zurueckgegeben.

Vor Updates das vollstaendige Volume einschliesslich `keys/vault.key` und
gegebenenfalls `keys/connector-setup.token`
sichern. Der Schluessel darf nicht verloren gehen oder ersetzt werden.
Das Volume und seine Sicherungen enthalten private Daten; die Verschluesselung
des Secret-Stores ersetzt weder Dateirechte noch Host-/Backup-Verschluesselung.
`docker compose down` behaelt das Volume, `down -v` loescht es unwiderruflich.
Kein Schluessel, Profil oder privater Export darf in den Build-Kontext oder
in ein Image kopiert werden. `.dockerignore` verwendet eine Positivliste.

Eine einzelne Datenbankkopie ersetzt diese vollstaendige Volumesicherung nicht.
Fuer eine bereits sauber geschlossene DuckDB steht im Entwicklungsstand ein
explizites, nicht ueberschreibendes Offline-Werkzeug zur Verfuegung:
`python -m steuerreport_v2.db.offline_snapshot --help`. Es prueft Kopie und
Tabellen und verweigert vorhandene WALs oder belegte Ziele. Es stoppt keine
Dienste und repariert keine abgestuerzte Datenbank. Anwendung, Rueckweg und
Grenzen: [Offline-Datenbankkopie](docs/OFFLINE_DATENBANKKOPIE.md).

Fuer den vollstaendigen persistenten Docker-Datenstand gibt es daneben den
separaten Betreiberhelfer `scripts/docker_state_v2.py`: Backup einer bereits
gestoppten Quelle, Archivpruefung und isolierte Wiederherstellung in neue
Volumes. Er wird nicht von der Webanwendung ausgefuehrt und benoetigt keinen
KI-Zugang. Ausfuehrung, Voraussetzungen und Grenzen:
[Docker-Backup und Restore](docs/DOCKER_BACKUP_RESTORE.md).

### Images veroeffentlichen

Der Workflow `Publish GHCR Image` startet bei veroeffentlichten Releases
oder manuell mit einem vorhandenen Release-Tag. Zuerst muss die vollstaendige
CI bestehen. Die Docker-Eingaben des Tags muessen mit dem geprueften
Quellstand uebereinstimmen; README und reine Test-/Workflow-Infrastruktur
duerfen abweichen. Der Build verwendet ausschliesslich den Release-Commit.

Bei einem manuellen Start vom Hauptbranch kann `cache_release_tag` auf einen
bereits veröffentlichten Release dieses Repositorys zeigen. Der Build liest
dessen Inline-Cache aus demselben GHCR-Paket über den unveränderlichen Digest.
Ohne abrufbaren Cache läuft der Build kalt. Die bestehenden Image- und
Containerprüfungen gelten in beiden Fällen. Der getrennte Workflow
`Docker-Cache auf getrennten Runnern` misst den Cache-Transfer und prüft
Layer-Identität, Lockfile-Invalidierung und Vault-Neustart mit Testdaten.

Vor dem Push werden Gitleaks, leere Betreiber-Vorlagen und ein leerer
Containerstart geprueft. Bekannte Scanner-Fehlalarme sind einzeln an exakte
Quellzeilen-Hashes gebunden; neue oder geaenderte Funde blockieren den Push.
Es gibt keine pauschale Ignore-Regel. Bereits vorhandene Versionen werden
nicht ueberschrieben, sondern nur bei passenden Quell-/Versionslabels erneut
geprueft. Ein zweiter frischer Runner zieht anschliessend den Registry-Digest
und prueft Frontend, API und fehlende Betreiberkonten mit neuem Datenvolume.

Nur der Publish-Job erhaelt `packages: write`. Der Pull-Pruefjob hat lediglich
Leserecht. Beide verwenden den kurzlebigen `GITHUB_TOKEN`, keine persoenlichen
Registry-Secrets im Quellstand oder Image. Die Nachweise stehen als
`ghcr-publication-*` und `ghcr-pull-verification-*` bei den Workflow-Artefakten.

## Bedienung Und Import

Das neue Bedienkonzept ist ab 0.2.0rc14 Bestandteil von `main` und des Images.
Implementierung, URL-Schema, Aktionswirkungen, Tests und die Abnahmematrix A01–A24 stehen in der
[UX-Übergabe](docs/UX_BEDIENKONZEPT_2026-10-26.md).
Mehrkonten, Vault und serverseitige Limits sind in der
[API-Einrichtungsdokumentation](docs/API_EINRICHTUNG_ABRUFLIMITS_2026-10-26.md)
beschrieben. Automatische Sync-Zeitplaene, Tages-/Monatsbudgets und verteilte
Mehrhost-Koordination sind noch nicht enthalten.

Unter **Hilfe & Anleitungen** (`/#help`) stehen durchsuchbare Arbeitsablaeufe,
haeufige Fragen, Begriffserklaerungen sowie alle HTML-/PDF-Leitfaeden bereit.
`Hilfe zum Bereich` oeffnet das passende Thema in einem neuen Tab, ohne
ungespeicherte Eingaben im Arbeitsbereich zu verwerfen. Der Hilfeeinstieg
benoetigt keine API-Verbindung und loest keine Modellanfrage aus.
Die Ablaufleiste bietet Orientierung, bestaetigt aber keine erledigten
Pruefungen. Auf schmalen Bildschirmen ist sie aufklappbar. Fragezeichen-Hilfen
funktionieren per Hover, Tastaturfokus und Touch; Escape schliesst sie.
Import und KI-Aufgaben zeigen die jeweils fehlende Voraussetzung direkt an.
Technische Administration und bereits eingerichtete KI-Verbindungen sind
eingeklappt, bleiben aber ausdruecklich zugaenglich.

Der Benutzerleitfaden wird als
[HTML](frontend/public/benutzerleitfaden.html) und
[PDF](frontend/public/benutzerleitfaden.pdf) mitgeliefert. Er beschreibt
Einrichtung, Originalexporte, Importfreigabe, Belegspuren, Jahresberichte und
Sicherungen einschliesslich Grenzen der vorhandenen API-Historienpfade.

Reproduzierbarer Browser-Smoke-Test mit synthetischen Daten (kein echter
Import, keine Modellanfrage): `python scripts/check_ux_browser_v2.py
--base-url http://localhost:5174`. Dafuer separat Playwright und Chromium
installieren. Testbelege und Screenshots landen in `artifacts/ux-browser/`.

Unter **Quellen & Wallets → Quelle oeffnen → Transaktionen abrufen** ist der
automatische Historienabruf an die ausgewaehlte Wallet oder einzelne
Boersenverbindung gebunden. Zeitraum, gegebenenfalls Handelspaare und externe
Anfrage bestaetigen; der Server sammelt Originalbelege und berechnet eine
isolierte Vorschau. Erst **Importieren und neu berechnen** mit benannter Person
und zwei Bestaetigungen uebernimmt die gepruefte Vorschau atomar.
Pause, Fortsetzen und Abbruch erhalten gespeicherte Seiten. Ein Neuladen startet
keinen Abruf. Nach einem Serverneustart ausdruecklich fortsetzen.

Solana-RPC sowie Spot-Historien fuer Binance, Bitget Classic, Pionex und Coinbase
Advanced sind enthalten; **keine pauschale Vollstaendigkeitszusage** fuer Rewards,
Earn, Derivate, alte/geschlossene Tokenkonten oder nicht verfuegbare Zeitraeume.
Binance/Pionex erfordern die tatsaechlich gehandelten Paare. Anbietergrenzen und
noch offene Klassifizierungen werden angezeigt. Siehe
[Historienimport und Grenzen](docs/AUTOMATISCHER_QUELLENIMPORT.md).

Der Dateiimport ist eine **zusaetzliche Moeglichkeit**, insbesondere fuer
historische/API-seitig nicht verfuegbare Belege. Unter
`Daten importieren > Dateiimport` koennen mehrere CSV-/Excel-Dateien
mit Quelle, Blattwahl, Vorschau, Originaldatei-Hash und Dublettenpruefung
bearbeitet werden. Erst eine ausdrueckliche Freigabe schreibt die Daten und
startet die vorhandene Pipeline. Der Importverlauf und JSON-Belegspuren
stehen ohne Expertenmodus bereit. Die CSV-Vorlage enthaelt nur Kopfzeilen.

Unterstuetzte Dateitypen: **CSV (UTF-8, Komma/Semikolon), XLSX und XLS**.
Ein erkanntes tabellarisches Layout ist erforderlich. Die
[Importformat-Referenz](docs/IMPORTFORMATE.md) nennt fuer jede angebotene Quelle
die Pflichtfelder, echten Spalten-Aliase, Beispiele und Zeit-/Zahlenregeln.
Sie ist im Importdialog als `Formate & Spalten` und separat als
[HTML](frontend/public/importformate.html) / [PDF](frontend/public/importformate.pdf)
verlinkt. Dort stehen sieben leere CSV-Vorlagen und eine
[Excel-Arbeitsmappe mit sieben Vorlagenblaettern](frontend/public/import-vorlagen/import-vorlagen.xlsx)
bereit. Importierbar bedeutet nicht steuerlich vollstaendig; insbesondere
sind beliebige Solscan-Exporte oder rohe RPC-JSON-Dateien nicht pauschal abgedeckt.

Technische Versionsvergleiche und Legacy-Cache-Aktionen sind keine
Benutzernavigation mehr. Bestehende Referenzdaten und fachliche Exportgates
werden dadurch nicht geloescht oder umgangen.

### Historische EUR-Preise Ohne KI

Unter **Portfolio & Haltefristen -> EUR-Preise ermitteln** lokal planen,
externe Suche ausdruecklich bestaetigen und die kumulative Vorschau pruefen.
Ab rc32 sucht die automatische Strategie zusaetzlich nahe historische
Zeitpunkte und nur bei nachgewiesen nativem SOL eine native SOL-Referenz.
Das ist keine globale SOL-/WSOL-Paritaetsannahme. Jeder akzeptierte Quote
bleibt am selben UTC-Tag, nicht nach dem ersten Ereignis und hoechstens eine
Stunde vom urspruenglichen Zielzeitpunkt entfernt.

Die UI setzt standardmaessig ein Gesamtbudget von 200 gestarteten
HTTP-Anfragen, einstellbar von 1 bis 1000, und hoechstens 50 je Abschnitt.
Mit **Ausstehende Abschnitte automatisch fortsetzen** umfasst die Zustimmung
weitere ausstehende Abschnitte innerhalb dieses Gesamtbudgets. Alternative
Suchversuche, Wiederholungen und FX zaehlen mit; fehlgeschlagene Zeilen
werden nicht endlos wiederholt. Kein automatischer Preisimport, keine
automatische Uebernahme der Neuberechnung oder steuerliche Entscheidung.

Gefundene Tagespreise schliessen keine offenen Klassifizierungsfragen und
sind keine vollstaendige steuerliche Freigabe. Eine synthetische 20-Tage-
Regression prueft den begrenzten Native-SOL-Fallback; lokale Ergebnisse und
gesonderte Releasebelege stehen in den Releasehinweisen. Reale
Installationszahlen und private Diagnoseergebnisse werden nicht veroeffentlicht.
Details und Pruefnachweise: [Preisablauf](docs/HISTORISCHE_EUR_PREISE.md)
und [rc32](docs/RELEASE_0.2.0rc32.md).

Unveroeffentlichte Weiterentwicklung fuer direkte Preisauftraege:
[Speicherbeleg und Ausgang nach einem Abbruch pruefen](docs/ISSUE_49_AKTUELLE_PORTFOLIOPREISE.md).
Ebenfalls unveroeffentlicht: [Stichtagsreferenz und Kurs-/FX-Zeitbeleg
auseinanderhalten](docs/STICHTAG_ZEITBELEGE.md). Ein Tagesanker oder eine
Tokenannahme ersetzt keinen Beobachtungs- oder Veroeffentlichungsnachweis.
Ein reiner originalgebundener Zulassungsbaustein und der korrigierte
historische Uebernahmenachweis sind getrennt dokumentiert:
[Belegzulassung und Nachweisgrenzen (Entwicklung)](docs/audit/ISSUE46_63_BELEGZULASSUNG_2026-11-15.md).
Der nachfolgende Entwicklungsstand macht unpruefbare Vorschauen in der Liste
sichtbar und verknuepft neu gebundene uebernommene Preis-IDs lesend mit ihren
Originaldateien. Dieser Importbeleg ist keine Zeit-/Methodenzulassung.
[Vertrag des Importbeleg-Readers](docs/audit/ISSUE46_IMPORTBELEG_READER_VERTRAG_2026-11-15.md).
Darauf aufbauend bietet der aktuelle Entwicklungszweig eine zweistufige
menschliche Preiszeit-/Methodenbestaetigung mit gebundenen Originalen und
ausdruecklichem append-only Widerruf. Keine KI, automatische Zustimmung oder
steuerliche Jahresfreigabe. Status und Grenzen:
[Vertrag](docs/audit/ISSUE46_MENSCHLICHE_PREISBESTAETIGUNG_VERTRAG_2026-11-15.md),
[Integrationsnachweis](docs/audit/ISSUE46_MENSCHLICHE_PREISBESTAETIGUNG_2026-11-15.md).
Preiszeilen/Checkpoint werden gemeinsam gespeichert, die anschliessende
Pipeline bleibt ein getrennter Schritt. Keine automatische Wiederholung und
keine Jahresfreigabe; der moderne historische Vorschauablauf bleibt erhalten.

## KI-Einrichtung

### Zweck Und Grenzen

Der Assistent hilft, **selbst eingegebene** Berichtsauszuege und Hinweise zu
erklaeren, Importspalten vorzuschlagen, moegliche Auffaelligkeiten in kleinen
Textausschnitten zu besprechen und Pruefnotizen zu entwerfen. Zusaetzlich liest
der Modus **Datenkorrekturen** ausgewaehlte Transaktions- und Preiszeilen und
erstellt validierte Vorschlaege fuer echte Datenbankaenderungen. Dateien,
Wallets, URLs oder beliebige Tabellen werden nicht selbststaendig abgefragt.
Jede Aufgabe ist unabhaengig; der Verlauf wird nicht als Chatkontext mitgesendet.
Die vier Aufgabentypen sind Kennzeichnungen, keine getrennten Pruefengines.
Es gibt keine automatische Anonymisierung des eingegebenen Texts.

Der [KI-Einsatzleitfaden](docs/KI_EINSATZLEITFADEN.md) beschreibt sechs konkrete
Einsatzfaelle, Eingaben, erwartbare Hilfen, notwendige Gegenpruefungen und
Beispielaufgaben. Er ist im Assistenten als Leitfaden und separat als
[HTML](frontend/public/ki-einsatzleitfaden.html) / [PDF](frontend/public/ki-einsatzleitfaden.pdf)
verfuegbar. Eine Modellantwort ist kein Beleg, kein exakter Summenabgleich
und keine steuerliche Freigabe. Datenkorrekturen benoetigen Einzelpruefung,
eine isoliert berechnete Vorschau und ausdrueckliche menschliche Freigabe.
Erst danach werden Datensaetze und neu berechnete Auswertungen atomar gespeichert.
Audit-JSON, Quellen-Hashes, Schutz vor veralteten Staenden, Wiederanwendung
bei neuen Laeufen und eine getrennt freizugebende Ruecknahme sind enthalten.
Unterstuetzt sind vorhandene Ereignisse und nicht abgeleitete Preise, nicht
beliebige SQL-, Datei-, Importprofil- oder Serveraenderungen.

### Einrichtung

Sieben konfigurierbare Fachagenten sind enthalten: Koordinator, Import/Quellen,
Krypto-Forensik, Wallet/FIFO, Steuer/Mining/Rewards, Preise/Stichtag und
Dokumentation/Audit. Unter `Fachagent > Agentenprofile einrichten` koennen
Aufgabenbeschreibung und Modell-ID je Anbieter gespeichert werden. Eine leere
Zuordnung verwendet das Standardmodell der aktiven Verbindung. Alle Rollen
nutzen die jeweils aktiv konfigurierte Verbindung, keine eigenen versteckten
Zugangsdaten und keine automatisch wechselnden Anbieter. Es gibt keine
automatische kostenpflichtige Ersatzwahl oder parallele Agentenkette.

Versioniertes Anwendungswissen beschreibt das echte Datenmodell und die
zugelassenen Werkzeuge. Rolle, Aufgabenbeschreibung, Wissens-Hash und
Modellzuordnung werden bei erfolgreichen Aufgaben und Korrekturvorschlaegen
mitgespeichert. Agenten sind Systemprofile, keine zusaetzlich trainierten
Modelle; sie erhalten keine zusaetzlichen Schreibrechte oder ungeprueften
Zugriff auf den gesamten Bestand. GET/PUT `/api/v1/ai/agents` verwaltet die
Profile ohne Modellaufruf. Geaenderte Profile sperren veraltete Auftraege.

Unter `Einrichtung > KI-Einrichtung` beziehungsweise `KI-Assistent` werden
lokale OpenAI-kompatible Server, **OpenRouter** und andere kompatible Cloud-APIs
konfiguriert. OpenRouter verwendet `https://openrouter.ai/api/v1`.
API-Keys werden nur verschluesselt im bestehenden Vault gespeichert und nicht
zurueckgegeben. Anbieter-/Adresswechsel erfordern das Ersetzen oder explizite
Entfernen des bisherigen Keys. Keine persoenlichen Endpunkte oder Modelle
sind vorbelegt. Aenderungen werden ohne Container-Neustart wirksam.

Cloud-Zugriffe bleiben standardmaessig deaktiviert. Modelle werden nur per
ausdruecklicher Aktion abgefragt. `Verbindung testen` sendet einen neutralen
Testtext mit begrenzter Antwortlaenge; auch dieser kann beim Anbieter Kosten
ausloesen. Eine echte Cloud-Aufgabe braucht zusaetzlich eine ausdrueckliche
Textfreigabe. Textaufgaben nutzen ausschliesslich den eingegebenen Text.
Datenkorrekturen senden zusaetzlich die zuvor angezeigten und ausgewaehlten
Datenzeilen; diese koennen echte Konten und Wallet-Adressen enthalten.
Ergebnisse sind Review-Hinweise, keine steuerlichen Entscheidungen.

Die Modellliste besitzt eine sichtbare Auswahl und Namens-/ID-Suche.
Bei OpenRouter ist `Nur Free-Modelle` anfangs aktiviert. Free wird anhand
der veroeffentlichten Prompt-/Completion- und gegebenenfalls Anfragepreise
klassifiziert, nicht anhand des Modellnamens. Unbekannte Preise gelten nicht
als kostenlos. Preise in USD und Kontextgroesse werden fuer die Auswahl
angezeigt. Filteraenderungen ersetzen kein ausgewaehltes Modell; ein bereits
gewaehltes kostenpflichtiges Modell bleibt entsprechend gekennzeichnet.

`POST /api/v1/ai/tasks` bleibt mit bestehenden Clients kompatibel und legt
Aufgaben an. Die explizite Ausfuehrung erfolgt ueber
`POST /api/v1/ai/tasks/{task_id}/execute`. Erfolgreiche Aufgaben werden nicht
erneut gesendet; Fehler werden nicht automatisch wiederholt. Die Anleitung
steht im [Benutzerleitfaden](frontend/public/benutzerleitfaden.html#ki).

## Eigenstaendiger Betrieb

Docker benoetigt keinen V1-Dienst. Binance, Bitget, Pionex und Coinbase werden
mit den in der V2-Administration gespeicherten Zugangsdaten direkt abgefragt.
Nicht verwendete Boersen muessen nicht eingerichtet werden. Fehlende
Zugangsdaten sind kein bestaetigter Nullbestand und loesen ohne explizit
konfigurierte Legacy-API keinen V1-Fallback aus.

Der V1-Credential-Uebernahmecheck ist nicht Bestandteil der Administration.
Die bestehende Legacy-API bleibt fuer ausdruecklich konfigurierte Migrationen
kompatibel, ist ohne Legacy-URL jedoch inaktiv und fuehrt keine externen
Anfragen oder Secret-Schreibvorgaenge aus. Historische Referenzimporte und
vorhandene Steuerstaende bleiben davon unberuehrt.

## Native Installation

Python ab 3.11.0 und fuer den Frontendbau Node.js 22 (wie in Docker und CI)
werden vorausgesetzt. Die Frontend-Abhaengigkeiten benoetigen mindestens
Node.js 20.19.0; Node 18 ist keine unterstuetzte Build-Baseline. Bei Nutzung
des fertigen Docker-Images sind Python und Node.js auf dem Host nicht erforderlich.
Das Runtime-Lockfile
enthaelt fuer diese Untergrenze `soupsieve==2.10`: Version 3.0.4 verlangt
Python 3.11.5. Der aeltere Pin verzichtet auf spaetere Aenderungen von Soup
Sieve; laut PyPI meldet 2.10 derzeit keine Advisories, waehrend 2.8.3 vier
bekannte Sicherheitsluecken hat. Bei Updates muessen Kompatibilitaet und
Sicherheit erneut geprueft werden. Die CI prueft Python 3.11.0; das im Dockerfile
gepinnt referenzierte Python-Image enthaelt derzeit 3.11.17. Ein neuer
Image-Digest oder ein Lockfile-Update erfordert eine erneute Pruefung.
Einzelheiten und reproduzierbare Tests stehen im
[Python-Lockfile-Audit](docs/audit/python-minimum-lock-issue47.md).

```bash
python3 -m pip install -c requirements-runtime.lock -e '.[dev]'
export STEUERREPORT_V2_ROOT="$PWD"
export STEUERREPORT_V2_DB="/pfad/zu/privaten/daten/steuerreport_v2.duckdb"
export STEUERREPORT_USERTRANSFER_ROOT="/pfad/zu/privaten/importen"
python3 -m uvicorn steuerreport_v2.api.app:app --host 127.0.0.1 --port 8010
```

Ohne expliziten Profilpfad legt die Settingsseite ein neues Profil unter
`~/.local/share/steuerreport/private_profile.json` an. Alternativ kann ein
vorhandenes Profil mit `STEUERREPORT_PRIVATE_PROFILE` und ein externer
Konfigurationsordner mit `STEUERREPORT_PRIVATE_CONFIG_DIR` eingebunden werden.
Eine vorhandene Installation muss ihre privaten Konfigurationen,
Datenbanken und Rohdaten separat sichern. Ohne Profil werden keine
persoenlichen Kontodefaults angenommen. Ein explizit konfiguriertes,
unlesbares Profil fuehrt zu einem Konfigurationsfehler. Fuer den nativen
Secret-Vault einmal initialisieren und den erzeugten Key-Pfad konfigurieren:

```bash
python -c 'from steuerreport_v2.container_entrypoint import initialize_state; initialize_state()'
export STEUERREPORT_V2_SECRET_VAULT_KEY_FILE="$HOME/.local/share/steuerreport/keys/vault.key"
export STEUERREPORT_V2_REQUIRE_ENCRYPTED_SECRETS=true
```

Frontend in einer weiteren Shell:

```bash
cd frontend
npm ci
npm run dev
```

Der lokale Frontend-Server verwendet Port 5174 und leitet API-Anfragen an
127.0.0.1:8010 weiter. Ein Produktionsbuild entsteht mit npm run build.
scripts/start_v2.sh bleibt ein standortspezifischer V1/V2-Deployhelfer.
Frontend und API verwenden standardmaessig denselben Origin. Fuer eine
getrennte Bereitstellung ist `VITE_API_BASE` beim Frontend-Build explizit
zu setzen.
API-Hostnamen werden mit `STEUERREPORT_ALLOWED_HOSTS` explizit freigegeben;
abweichende Browser-Origins nur mit `STEUERREPORT_CORS_ORIGINS` (Kommaliste).
Diese Sicherheitseinstellungen bleiben bewusst Bootstrap-Konfiguration,
nicht ueber eine noch unauthentifizierte Settingsseite veraenderbar.

## Dokumentation und Pruefung

- [Datenschutz und private Konfiguration](docs/750_PRIVACY_CLEAN_SOFTWARE_2026-10-25.md)
- [API-Vertraege](docs/API_CONTRACTS_V2.md)
- [Mobile API](docs/007_MOBILE_APP_API_INTEGRATION_2026-08-26.md)
- [Endpoint-Referenz](docs/626_API_ENDPOINT_REFERENZ_VOLLSTAENDIG_2026-07-05.md)
- [OpenAPI](docs/openapi/steuerreport-v2-openapi.json)

```bash
python3 -m pytest tests/unit -q
python3 scripts/check_private_data_v2.py
python3 scripts/export_openapi_v2.py --check
python3 scripts/generate_api_endpoint_reference_v2.py --check
```

Tests verwenden ausschliesslich generierte Kontokennungen aus einem eigenen
Fixture-Profil. Private Originalimporte und steuerliche Fallberichte sind
kein Teil dieses Software-Repositorys. Oeffentliche Token-Mints und
Protokolladressen sind keine privaten Betreiberkonten.

Die API hat keine globale Benutzeranmeldung. Bestehende Mobile-Sitzungen
schuetzen nur ihre jeweiligen Schnittstellen. Betrieb im vertrauenswuerdigen
LAN/VPN oder hinter TLS und einem Auth-Gateway; keine direkte Freigabe ins
Internet. Ergebnisse bleiben technische Berechnungen mit Beleg- und
Review-Grenzen. PDF-Dateien sind auf jeweils 100 Seiten begrenzt.
