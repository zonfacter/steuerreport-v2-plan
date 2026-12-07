import { useEffect, useRef, useState } from "react";
import { Download, RefreshCw } from "lucide-react";
import { API_BASE } from "../api-base";
import { sha256Bytes } from "../sha256";
import { canonicalDecimal, money, timestamp } from "./resource";

type AuditAmount = string | null;
type AuditDelta = {
  position_kind: string; change_kind: string; stable_event_id_or_fingerprint: string;
  asset: string | null; source: string | null; old_value_eur: AuditAmount;
  new_value_eur: AuditAmount; value_delta_eur: AuditAmount;
  quantity_old: AuditAmount; quantity_new: AuditAmount;
  fifo_lot_old: string | null; fifo_lot_new: string | null;
  cause: string; cause_explanation: string; review_required: boolean;
};
type AuditReconciliation = {
  key: string; label: string; reference_value_eur: AuditAmount; current_value_eur: AuditAmount;
  aggregate_delta_eur: AuditAmount; individual_delta_eur: AuditAmount;
  residual_eur: AuditAmount; status: "reconciled" | "reconciliation_failed" | "not_available";
};
export type FilingAuditReport = {
  schema_version: "tax-filing-audit-v3"; year: number; report_id: string;
  generated_at_utc: string; detail_comparison_status: "partial" | "not_available";
  status: "reconciled" | "reconciliation_failed" | "integrity_blocked" | "review_required";
  report_content_sha256: string; markdown_content_sha256: string;
  reference: { snapshot_id: string; integrity_status: string } | null;
  tax_line_count_reference: number | null; tax_line_count_current: number;
  reconciliation: AuditReconciliation[]; deltas: AuditDelta[]; open_review_points: string[];
};

const PAGE_SIZE = 20;
const MAX_ROWS = 100_000;
const MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024;
const HASH = /^[a-f0-9]{64}$/;
const BAD_RESPONSE = "Der Serververgleich passt nicht zum ausgewählten Jahr oder zum unterstützten Berichtformat. Keine Downloadfreigabe.";
const STATUS_LABELS: Record<FilingAuditReport["status"], string> = {
  reconciled: "Aggregatdifferenzen rechnerisch erklärt",
  reconciliation_failed: "Aggregatüberleitung nicht vollständig erklärt",
  integrity_blocked: "Integritätsprüfung blockiert",
  review_required: "Fachprüfung erforderlich",
};
const KIND_LABELS: Record<string, string> = {
  tax_line: "Steuerzeile", reward_income_position: "Reward-/Einkommensposition", derivative_line: "Derivatezeile",
  added: "Nur im aktuellen Vergleich", removed: "Nur im Referenzvergleich", changed: "Geändert",
};
const CAUSE_LABELS: Record<string, string> = {
  new_import: "Neuer Import", previously_unconsidered_source: "Zuvor unberücksichtigte Quelle",
  fifo_lot_assignment: "Lotzuordnung", price_or_fx_change: "Preis-/FX-Änderung",
  holding_period_classification: "Haltefrist", rewards_mining_staking: "Reward-/Mining-/Staking-Einordnung",
  derivatives: "Derivate", correction_or_deletion: "Korrektur oder Löschung", unknown: "Ursache nicht belegt",
};

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error(BAD_RESPONSE);
  return value as Record<string, unknown>;
}
function text(value: unknown, max = 4096): string {
  if (typeof value !== "string" || value.length > max) throw new Error(BAD_RESPONSE);
  return value;
}
function optionalText(value: unknown): string | null {
  return value === null || value === undefined ? null : text(value);
}
function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) throw new Error(BAD_RESPONSE);
  return value;
}
function amount(value: unknown): AuditAmount {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string" || value.length > 512 || canonicalDecimal(value) === null) throw new Error(BAD_RESPONSE);
  return value;
}
function rows(value: unknown): unknown[] {
  if (!Array.isArray(value) || value.length > MAX_ROWS) throw new Error(BAD_RESPONSE);
  return value;
}

export async function readBoundedAuditBytes(response: Response, signal: AbortSignal, maxBytes = MAX_DOWNLOAD_BYTES): Promise<Uint8Array<ArrayBuffer>> {
  const length = response.headers.get("Content-Length");
  if (length !== null && (!/^\d{1,20}$/.test(length) || BigInt(length) > BigInt(maxBytes))) {
    await response.body?.cancel().catch(() => undefined);
    throw new Error("Auditantwort überschreitet die zulässige Größe. Lesen abgebrochen.");
  }
  if (!response.body) throw new Error("Auditantwort enthält keinen lesbaren Inhalt.");
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  const cancel = () => { void reader.cancel().catch(() => undefined); };
  signal.addEventListener("abort", cancel, { once: true });
  try {
    while (true) {
      if (signal.aborted) throw new Error("Lesen der Auditantwort wurde abgebrochen.");
      const { done, value } = await reader.read();
      if (signal.aborted) throw new Error("Lesen der Auditantwort wurde abgebrochen.");
      if (done) break;
      if (value.byteLength > maxBytes - total) throw new Error("Auditantwort überschreitet die zulässige Größe. Lesen abgebrochen.");
      total += value.byteLength;
      chunks.push(value);
    }
    const content = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) { content.set(chunk, offset); offset += chunk.byteLength; }
    return content;
  } catch (caught) {
    await reader.cancel().catch(() => undefined);
    throw caught;
  } finally {
    signal.removeEventListener("abort", cancel);
    reader.releaseLock();
  }
}

function jsonContent(bytes: Uint8Array): unknown {
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    throw new Error("Der Server hat keinen gültigen UTF-8-JSON-Auditinhalt geliefert. Keine Downloadfreigabe.");
  }
}

/** Reject a mixed year/schema or lossy numeric money response before rendering it. */
export function parseFilingAuditReport(value: unknown, year: string): FilingAuditReport {
  const raw = object(value);
  const contentHash = text(raw.report_content_sha256, 64);
  const markdownHash = text(raw.markdown_content_sha256, 64);
  if (raw.schema_version !== "tax-filing-audit-v3" || raw.year !== Number(year)
    || !HASH.test(contentHash) || !HASH.test(markdownHash)
    || raw.report_id !== `tax-filing-audit-${year}-${contentHash.slice(0, 24)}`
    || !["partial", "not_available"].includes(String(raw.detail_comparison_status))
    || !Object.hasOwn(STATUS_LABELS, String(raw.status))) throw new Error(BAD_RESPONSE);
  const reference = raw.reference === null ? null : object(raw.reference);
  return {
    schema_version: "tax-filing-audit-v3", year: Number(year), report_id: text(raw.report_id),
    generated_at_utc: text(raw.generated_at_utc),
    detail_comparison_status: raw.detail_comparison_status as FilingAuditReport["detail_comparison_status"],
    status: raw.status as FilingAuditReport["status"],
    report_content_sha256: contentHash, markdown_content_sha256: markdownHash,
    reference: reference && { snapshot_id: text(reference.snapshot_id), integrity_status: text(reference.integrity_status) },
    tax_line_count_reference: raw.tax_line_count_reference === null ? null : count(raw.tax_line_count_reference),
    tax_line_count_current: count(raw.tax_line_count_current),
    reconciliation: rows(raw.reconciliation).map((value) => {
      const row = object(value);
      if (!["reconciled", "reconciliation_failed", "not_available"].includes(String(row.status))) throw new Error(BAD_RESPONSE);
      return {
        key: text(row.key), label: text(row.label), reference_value_eur: amount(row.reference_value_eur),
        current_value_eur: amount(row.current_value_eur), aggregate_delta_eur: amount(row.aggregate_delta_eur),
        individual_delta_eur: amount(row.individual_delta_eur), residual_eur: amount(row.residual_eur),
        status: row.status as AuditReconciliation["status"],
      };
    }),
    deltas: rows(raw.deltas).map((value) => {
      const row = object(value);
      if (typeof row.review_required !== "boolean") throw new Error(BAD_RESPONSE);
      return {
        position_kind: text(row.position_kind), change_kind: text(row.change_kind),
        stable_event_id_or_fingerprint: text(row.stable_event_id_or_fingerprint),
        asset: optionalText(row.asset), source: optionalText(row.source),
        old_value_eur: amount(row.old_value_eur), new_value_eur: amount(row.new_value_eur),
        value_delta_eur: amount(row.value_delta_eur), quantity_old: amount(row.quantity_old),
        quantity_new: amount(row.quantity_new), fifo_lot_old: optionalText(row.fifo_lot_old),
        fifo_lot_new: optionalText(row.fifo_lot_new), cause: text(row.cause),
        cause_explanation: text(row.cause_explanation), review_required: row.review_required,
      };
    }),
    open_review_points: rows(raw.open_review_points).map((value) => text(value)),
  };
}

function Amount({ value }: { value: AuditAmount }) {
  return value === null ? <span>Unbekannt / nicht verfügbar</span> : <><span>{money(value)}</span><small style={{ display: "block", overflowWrap: "anywhere" }}>Exakt: {value} EUR</small></>;
}

export function auditReconciliationLabel(row: AuditReconciliation): string {
  if (row.status === "reconciled") return "Rechnerisch erklärt";
  if (row.status === "reconciliation_failed") return "Rest ungeklärt";
  return row.aggregate_delta_eur === null ? "Referenzsumme fehlt" : "Einzelpositionsnachweis fehlt";
}

export function TaxFilingAuditPanel({ year }: { year: string }) {
  const [state, setState] = useState<{ year: string; report?: FilingAuditReport; jsonSha256?: string; stale: boolean; error: string }>({ year, stale: false, error: "" });
  const [busy, setBusy] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [page, setPage] = useState(1);
  const serial = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const running = useRef(false);
  const downloading = useRef(false);
  const validYear = /^[12]\d{3}$/.test(year);
  const report = state.year === year ? state.report : undefined;
  const jsonSha256 = state.year === year ? state.jsonSha256 : undefined;
  const stale = !!report && state.stale;
  const unavailable = !report || !jsonSha256 || stale || busy || downloadBusy;

  useEffect(() => {
    ++serial.current;
    controller.current?.abort();
    running.current = false;
    downloading.current = false;
    setBusy(false); setDownloadBusy(false); setPage(1); setNotice("");
    setState({ year, stale: false, error: "" });
    const invalidate = () => {
      ++serial.current;
      controller.current?.abort();
      running.current = false; downloading.current = false;
      setBusy(false); setDownloadBusy(false); setNotice("");
      setState((previous) => ({ ...previous, stale: !!previous.report }));
    };
    window.addEventListener("steuerreport:refresh", invalidate);
    return () => { ++serial.current; controller.current?.abort(); window.removeEventListener("steuerreport:refresh", invalidate); };
  }, [year]);

  const load = async () => {
    if (running.current || downloading.current || !validYear) return;
    running.current = true;
    const version = ++serial.current;
    const request = new AbortController(); controller.current = request;
    setBusy(true); setNotice(""); setPage(1);
    setState((previous) => ({ ...previous, stale: !!previous.report, error: "" }));
    try {
      const response = await fetch(`${API_BASE}/api/v1/tax-years/${year}/filing-audit-report`, { signal: request.signal });
      if (!response.ok) throw new Error(response.status === 409 ? "Referenz, Eingaben oder Auditdateien sind nicht verlässlich lesbar. Detailvergleich nicht bestätigt; Voraussetzungen prüfen." : "Der Detailvergleich konnte nicht erstellt werden. Erneut versuchen.");
      const envelope = object(jsonContent(await readBoundedAuditBytes(response, request.signal)));
      if (envelope.status !== "ok") throw new Error("Der Server hat den Detailvergleich nicht bestätigt.");
      const next = parseFilingAuditReport(envelope.data, year);
      const jsonHash = response.headers.get("X-Steuerreport-Audit-JSON-SHA256");
      if (response.headers.get("X-Steuerreport-Audit-Report-ID") !== next.report_id || !jsonHash || !HASH.test(jsonHash)) throw new Error("Die Antwort enthält keine gültige Bindung der Auditdateien. Keine Downloadfreigabe.");
      if (version === serial.current && !request.signal.aborted) setState({ year, report: next, jsonSha256: jsonHash, stale: false, error: "" });
    } catch (caught) {
      if (version === serial.current && !request.signal.aborted) setState((previous) => ({ ...previous, stale: !!previous.report, error: caught instanceof Error ? caught.message : "Der Detailvergleich konnte nicht erstellt werden." }));
    } finally {
      if (version === serial.current) { running.current = false; setBusy(false); }
    }
  };

  const download = async (format: "json" | "md") => {
    if (!report || !jsonSha256 || unavailable || downloading.current || running.current) return;
    downloading.current = true;
    const version = serial.current;
    const request = new AbortController(); controller.current = request;
    setDownloadBusy(true); setNotice("");
    try {
      const path = `/api/v1/tax-years/${year}/filing-audit-report.${format}?expected_report_id=${encodeURIComponent(report.report_id)}`;
      const response = await fetch(API_BASE + path, { signal: request.signal });
      if (!response.ok) throw new Error(response.status === 409 ? "Der angezeigte Prüfstand ist nicht mehr bestätigt. Detailvergleich ausdrücklich erneut erstellen; Download gesperrt." : "Auditdatei konnte nicht geladen werden. Detailvergleich erneut erstellen.");
      if (response.headers.get("X-Steuerreport-Audit-Report-ID") !== report.report_id) throw new Error("Die Downloadantwort ist nicht an den angezeigten Prüfstand gebunden. Download gesperrt.");
      const bytes = await readBoundedAuditBytes(response, request.signal);
      if (format === "json") {
        const hash = Array.from(await sha256Bytes(bytes), (value) => value.toString(16).padStart(2, "0")).join("");
        if (hash !== jsonSha256) throw new Error("JSON-Datei weicht von der beim Anzeigen gebundenen Datei ab. Download gesperrt.");
        const downloaded = parseFilingAuditReport(jsonContent(bytes), year);
        if (downloaded.report_id !== report.report_id || downloaded.markdown_content_sha256 !== report.markdown_content_sha256) throw new Error("Auditinhalt weicht vom angezeigten Prüfstand ab. Download gesperrt.");
      } else {
        const hash = Array.from(await sha256Bytes(bytes), (value) => value.toString(16).padStart(2, "0")).join("");
        if (hash !== report.markdown_content_sha256) throw new Error("Markdown-Inhalt weicht vom angezeigten Prüfstand ab. Download gesperrt.");
      }
      if (version !== serial.current || request.signal.aborted) return;
      const url = URL.createObjectURL(new Blob([bytes], { type: format === "json" ? "application/json" : "text/markdown;charset=utf-8" }));
      const link = document.createElement("a"); link.href = url; link.download = `${report.report_id}.${format}`; link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice("Gebundene Auditdatei dem Browser zum Speichern bereitgestellt. Keine Bestätigung des lokalen Speichervorgangs und keine Jahresfreigabe.");
    } catch (caught) {
      if (version === serial.current && !request.signal.aborted) setState((previous) => ({ ...previous, stale: true, error: caught instanceof Error ? caught.message : "Auditdatei konnte nicht verifiziert werden. Download gesperrt." }));
    } finally {
      if (version === serial.current) { downloading.current = false; setDownloadBusy(false); }
    }
  };

  const pages = Math.max(1, Math.ceil((report?.deltas.length ?? 0) / PAGE_SIZE));
  const shown = report?.deltas.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE) ?? [];
  return <section aria-label={`Abgabestand und Detailvergleich ${year}`} style={{ minWidth: 0 }}>
    <h3>Abgabestand und Detailvergleich · {year}</h3>
    <p>Vergleicht den vorhandenen Referenzstand mit dem aktuellen Jahresstand und erzeugt oder liest private JSON-/Markdown-Auditdateien. Es werden keine Finanzdaten, Originalbelege oder fachlichen Entscheidungen geändert und keine Anbieter abgefragt.</p>
    <p><strong>Partieller Vergleich, keine Jahresfreigabe.</strong> Gleiche Jahressummen beweisen keine Gleichheit aller Ereignisse, Ursprungslots oder Preisbelege. Fehlende alte IDs und Belege bleiben offen.</p>
    {!validYear && <p role="alert">Das ausgewählte Jahr ist ungültig.</p>}
    <div className="wsActionFooter"><button type="button" disabled={!validYear || busy || downloadBusy} onClick={() => void load()}><RefreshCw size={16} />{busy ? "Detailvergleich wird erstellt" : report ? "Detailvergleich erneut erstellen" : "Detailvergleich erstellen"}</button></div>
    {busy && <p role="status">Der Jahresvergleich wird berechnet. Ein vorheriger Stand bleibt nur zur Orientierung sichtbar; Downloads sind gesperrt.</p>}
    {stale && <p role="status">Vorheriger Prüfstand nicht mehr aktuell bestätigt. Detailvergleich ausdrücklich erneut erstellen; Downloads sind gesperrt.</p>}
    {state.year === year && state.error && <p role="alert" className="error">{state.error}</p>}
    {notice && <p role="status">{notice}</p>}
    {report && <>
      <p><strong>{STATUS_LABELS[report.status]}</strong> · {report.detail_comparison_status === "partial" ? "Detailabdeckung partiell" : "Detailabdeckung nicht verfügbar"} · erstellt {timestamp(report.generated_at_utc)}</p>
      <p>{report.reference ? `Referenz ${report.reference.snapshot_id}; Integritätsstatus ${report.reference.integrity_status}.` : "Kein unveränderlicher Referenzstand vorhanden. Ein Alt-/Neu-Vergleich ist damit nicht vollständig verfügbar."} Steuerzeilen: Referenz {report.tax_line_count_reference === null ? "unbekannt" : report.tax_line_count_reference}, aktuell {report.tax_line_count_current}.</p>
      <details><summary>Prüfbindung</summary><dl style={{ overflowWrap: "anywhere" }}><dt>Bericht-ID</dt><dd><code>{report.report_id}</code></dd><dt>Auditinhalt SHA-256</dt><dd><code>{report.report_content_sha256}</code></dd><dt>Markdown SHA-256</dt><dd><code>{report.markdown_content_sha256}</code></dd></dl></details>
      <h4>Überleitung der Jahresaggregate</h4>
      <div className="wsTableScroll"><table><thead><tr><th>Bereich</th><th>Referenz</th><th>Aktuell</th><th>Aggregatdelta</th><th>Einzeldeltas</th><th>Restdifferenz</th><th>Überleitung</th></tr></thead><tbody>{report.reconciliation.slice(0, 50).map((row, index) => <tr key={`${row.key}:${index}`}><td>{row.label}</td><td><Amount value={row.reference_value_eur} /></td><td><Amount value={row.current_value_eur} /></td><td><Amount value={row.aggregate_delta_eur} /></td><td><Amount value={row.individual_delta_eur} /></td><td><Amount value={row.residual_eur} /></td><td>{auditReconciliationLabel(row)}</td></tr>)}</tbody></table></div>
      {report.reconciliation.length > 50 && <p>Anzeige auf 50 Aggregatzeilen begrenzt. Der gebundene JSON-Bericht enthält den vollständigen Serverumfang.</p>}
      <h4>Ermittelte Positionsänderungen</h4>
      {report.deltas.length > 0 && <p>Bei fehlender eindeutiger Identität bleibt die Zuordnung zwischen Referenz und aktuellem Lauf offen.</p>}
      {shown.length === 0 ? <p>Keine Positionsdeltas ermittelt. Das bestätigt bei partieller oder fehlender Detailabdeckung keine vollständige Positionsgleichheit.</p> : <div className="wsTableScroll"><table><thead><tr><th>Position</th><th>Änderung</th><th>Alt</th><th>Neu</th><th>Delta</th><th>Ursache und Belege</th></tr></thead><tbody>{shown.map((row, index) => <tr key={`${page}:${index}`}><td style={{ maxWidth: "24rem", overflowWrap: "anywhere" }}>{KIND_LABELS[row.position_kind] ?? "Position"} · {row.asset ?? "Asset unbekannt"}<br /><code>{row.stable_event_id_or_fingerprint}</code>{row.source && <small style={{ display: "block" }}>Quelle: {row.source}</small>}</td><td>{KIND_LABELS[row.change_kind] ?? "Nicht eingeordnet"}</td><td><Amount value={row.old_value_eur} /></td><td><Amount value={row.new_value_eur} /></td><td><Amount value={row.value_delta_eur} /></td><td style={{ maxWidth: "30rem", overflowWrap: "anywhere" }}><strong>{CAUSE_LABELS[row.cause] ?? "Ursache nicht belegt"}</strong><p>{row.cause_explanation}</p><details><summary>Mengen und Lotbezug</summary><p>Menge alt: {row.quantity_old ?? "unbekannt"}; neu: {row.quantity_new ?? "unbekannt"}.</p><p>Lot alt: {row.fifo_lot_old ?? "unbekannt"}; neu: {row.fifo_lot_new ?? "unbekannt"}.</p></details>{row.review_required && <small>Fachliche Prüfung erforderlich</small>}</td></tr>)}</tbody></table></div>}
      <nav aria-label="Audit-Positionsseiten" className="wsPager"><span role="status">{report.deltas.length} Positionsdeltas · Seite {page} von {pages} · höchstens {PAGE_SIZE} je Seite</span><div className="buttonRow"><button type="button" disabled={page <= 1} onClick={() => setPage((value) => value - 1)}>Vorherige Delta-Seite</button><button type="button" disabled={page >= pages} onClick={() => setPage((value) => value + 1)}>Nächste Delta-Seite</button></div></nav>
      <h4>Offene fachliche Punkte</h4>
      {report.open_review_points.length ? <ul>{report.open_review_points.slice(0, 100).map((point, index) => <li key={index}>{point}</li>)}</ul> : <p>Keine zusätzlichen Prüfpunkte gemeldet. Der ausgewiesene Teilumfang bleibt maßgeblich.</p>}
      {report.open_review_points.length > 100 && <p>Weitere {report.open_review_points.length - 100} Punkte stehen im gebundenen JSON-Bericht.</p>}
      <div className="wsActionFooter"><button type="button" disabled={unavailable} onClick={() => void download("json")}><Download size={16} /> Audit JSON herunterladen</button><button type="button" disabled={unavailable} onClick={() => void download("md")}><Download size={16} /> Audit Markdown herunterladen</button></div>
      {downloadBusy && <p role="status">Auditdatei und Bindung an den angezeigten Prüfstand werden geprüft.</p>}
    </>}
  </section>;
}
