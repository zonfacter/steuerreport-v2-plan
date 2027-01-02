# Steuerreport V2 0.2.0rc62

## Deutsch

### Importverzeichnisse und Belege

Der Betreiber legt das Importverzeichnis mit `STEUERREPORT_USERTRANSFER_ROOT` fest. In Docker ist es `/state/imports`. Für Belege gilt `STEUERREPORT_ARTIFACT_ROOT`, standardmäßig `/state/var/staging_audits` in Docker. Die Weboberfläche akzeptiert reguläre Dateien innerhalb des passenden Verzeichnisses. Relative Pfade beginnen dort. Verknüpfungen und übergeordnete Verzeichnisse sind ausgeschlossen. Die mitgelieferte Kurskonfiguration bleibt verfügbar.

Lege zum Beispiel eine WISO-Kopie unter `/state/imports/wiso/jahr.csv` ab und verwende `wiso/jahr.csv`. Das Einfügen von CSV-Text bleibt möglich. Prüfe vor dem Update bisherige absolute Pfade. Vorhandene Originale bleiben unverändert. Beschränke Schreibrechte für Importordner auf vertrauenswürdige Personen.

### Dienste

Für Solana stehen die öffentlichen Solana-Netze sowie Mainnet und Devnet von Helius zur Verfügung. Neue URLs in der Oberfläche dürfen keine Zugangsdaten enthalten. Konfiguriere private V1- und LLM-Dienste direkt am Host mit `STEUERREPORT_V1_CONNECTOR_BASE_URL` und `STEUERREPORT_LOCAL_LLM_BASE`. Für die Auswahl zusätzlicher öffentlicher HTTPS-Dienste in der Oberfläche kann der Betreiber vertrauenswürdige Hostnamen in `STEUERREPORT_PUBLIC_SERVICE_HOSTS` durch Kommas getrennt freigeben. Alle aufgelösten Adressen müssen öffentlich sein.

### Betrieb und Prüfung

Sichere vor dem Wechsel Datenvolume, Einstellungen und Vault-Schlüssel gemeinsam. Prüfe nach dem Start die Version und einen lokalen Import in der Vorschau. Die neuen Tests verwenden künstliche Belege und nachgebildete Anbieterantworten. Die Anwendung benötigt weiterhin ein vertrauenswürdiges Netz oder vorgeschaltete Authentifizierung und TLS. Steuerberechnung und FIFO entsprechen [rc61](RELEASE_0.2.0rc61.md).

## English

### Import and evidence directories

The operator sets `STEUERREPORT_USERTRANSFER_ROOT`, which defaults to `/state/imports` in Docker. Evidence uses `STEUERREPORT_ARTIFACT_ROOT`, defaulting to `/state/var/staging_audits` in Docker. The web interface accepts regular files inside the applicable directory. Relative paths start there. Links and parent-directory traversal are rejected. The bundled price configuration remains available.

For example, place a WISO copy at `/state/imports/wiso/year.csv` and enter `wiso/year.csv`. Pasting CSV text still works. Review existing absolute paths before upgrading. Existing originals stay in place. Limit write access to trusted operators.

### Services

Solana requests support the public Solana networks and Helius mainnet and devnet. Do not include credentials in URLs entered in the web interface. Configure private V1 and LLM services on the host with `STEUERREPORT_V1_CONNECTOR_BASE_URL` and `STEUERREPORT_LOCAL_LLM_BASE`. To allow additional public HTTPS services in the interface, set `STEUERREPORT_PUBLIC_SERVICE_HOSTS` to a comma-separated list of trusted hostnames. All resolved addresses must be public.

### Operations and verification

Back up the data volume, settings and vault key together before upgrading. Check the version and run a local import preview after startup. The new regression tests use generated records and simulated provider responses. Keep the application on a trusted network or provide authentication and TLS at the network boundary. Tax and FIFO calculations are unchanged from [rc61](RELEASE_0.2.0rc61.md).
