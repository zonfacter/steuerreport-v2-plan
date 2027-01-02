import { type ReactNode, useEffect, useRef, useState } from "react";
import { ArrowRight, Download, FileText, RefreshCw } from "lucide-react";
import { fifoSubtotal } from "./fifo-values";
import { API_BASE } from "../api-base";
import { navigateView, useViewState } from "./view-state";
import { ApiReadError, money, readApi, timestamp, useResource } from "./resource";
import { DetailPanel, Empty, ResourceNotice, TabPanel, Tabs } from "./Ui";
import { StatusSummary } from "./DashboardWorkspace";
import { TaxYearPdfReports } from "./TaxYearPdfReports";
import { TaxFilingAuditPanel } from "./TaxFilingAuditPanel";
import { ExportWarnings, exportWarningMessages } from "./ExportWarnings";
import type { Status } from "./types";

type Annual = { year: number; fifo_valuation_pending?: number; state: string; realized_gain_loss_eur: string; tax_free_gain_loss_eur: string; rewards_income_eur: string; derivative_pnl_eur: string; taxable_disposal_proceeds_eur: string; acquisition_cost_eur: string; tax_lines_count: number; issues: { code: string; message: string }[]; methodology: string };
type ExportReadiness = { warnings?: { code: string; message: string }[] };
export function YearWorkspace({ kind, technical, onMode, onAvailableTaxYears }: { kind: "tax" | "export"; technical: ReactNode; onAvailableTaxYears: (years: number[]) => void; onMode: (mode: string) => void }) {
  const { view, set } = useViewState(kind);
  useEffect(() => { onMode(view.tab); }, [view.tab]);
  const status = useResource<Status>(`${kind}-status:${view.year}`, (signal) => readApi(`/api/v1/workspace/status?year=${view.year}`, signal));
  const year = useResource<Annual>(`${kind}-year:${view.year}`, (signal) => readApi(`/api/v1/tax-years/${view.year}`, signal));
  const exportReadiness = useResource<ExportReadiness>(kind === "export" ? "year-export-readiness" : null, (signal) => readApi("/api/v1/export/readiness", signal));
  const [download, setDownload] = useState<"zip" | "csv" | null>(null);
  useEffect(() => { setDownload(null); }, [view.year]);
  const current = status.status === "ready" && !status.stale && status.key === `${kind}-status:${view.year}` && status.data?.year === Number(view.year) ? status.data : undefined;
  useEffect(() => {
    if (current?.available_years) onAvailableTaxYears(current.available_years);
  }, [current?.available_years, onAvailableTaxYears]);
  const annualCurrent = year.status === "ready" && !year.stale && year.key === `${kind}-year:${view.year}` && year.data?.year === Number(view.year);
  const pendingFifo = annualCurrent ? year.data?.fifo_valuation_pending ?? 0 : 0;
  const fifoWarning = pendingFifo > 0
    ? `Für ${view.year} ${pendingFifo === 1 ? "ist ein FIFO-Vorgang" : `sind ${pendingFifo} FIFO-Vorgänge`} noch nicht bewertet. Die Teilsummen enthalten nur bewertete Veräußerungen. Bitte prüfe die fehlenden Kurse und Gebühren.`
    : "";
  const binding = current?.readiness.snapshot_binding_status;
  const finalAvailable = pendingFifo === 0 && !!(current?.final_available && current.preview_available && annualCurrent && !current.calculation_stale && binding === "current" && current.readiness.can_file_without_review && current.readiness.ready_years.includes(Number(view.year)));
  const bindingLabel = !current ? status.status === "error" ? "Prüfstand nicht verfügbar" : "Prüfstand wird geladen" : binding ? ({ missing: "Methoden-Prüfstand fehlt", unbound: "Methoden-Prüfstand ohne Eingangsbindung", stale: "Eingangsbindung veraltet", current: "Eingangsbindung aktuell" }[binding]) : "Eingangsbindung nicht bestätigt";
  const packageLabel = finalAvailable ? "Jahres-Belegpaket" : "Vorschau-Belegpaket";
  const issues = current?.review.issues.filter((issue) => issue.tax_year == null || issue.tax_year === Number(view.year)) ?? [];
  const globalWarnings = exportReadiness.data?.warnings?.filter((warning) => warning.code === "parity_review_open" || warning.code === "tax_calculation_missing") ?? [];
  const scopedWarnings = current?.export_warnings;
  const currentWarnings = scopedWarnings ? exportWarningMessages(scopedWarnings) : [
    ...(finalAvailable ? [] : ["Die fachliche Freigabe zur steuerlichen Abgabe ist für dieses Jahr offen."]),
    ...(current?.calculation_stale ? ["Die gespeicherte Berechnung ist veraltet. Der Bericht weist den verwendeten Stand aus."] : []),
    ...(!current ? ["Der aktuelle Prüfstatus konnte noch nicht bestätigt werden."] :
      !current.preview_available ? ["Es ist noch keine vollständige Jahresberechnung bestätigt."] : []),
    ...exportWarningMessages(issues),
  ];
  const warnings = [
    ...currentWarnings,
    ...(fifoWarning ? [fifoWarning] : []),
    ...exportWarningMessages(globalWarnings.filter((warning) => warning.code === "parity_review_open" || !scopedWarnings)),
    ...(annualCurrent ? exportWarningMessages(year.data?.issues) : []),
  ];
  const safeStatus = current && { ...current, final_available: finalAvailable, summary: finalAvailable ? current.summary : current.preview_available ? "Export verfügbar · fachliche Jahresfreigabe offen" : "Noch keine berechnete Jahresvorschau bestätigt", dimensions: { ...current.dimensions, year: finalAvailable ? current.dimensions.year : "Fachliche Jahresfreigabe offen", export: finalAvailable ? current.dimensions.export : "Download mit Hinweisen" } };
  const standard = kind === "tax" ? "guided" : "packages";
  return <section className="wsPage" aria-label={kind === "tax" ? "Steuerjahr und Voraussetzungen" : "Berichte mit eindeutigem Umfang"}>
    <ResourceNotice resource={status} label="Jahresvoraussetzungen" />{safeStatus && <StatusSummary status={safeStatus} />}
    <section aria-label="Paketstatus und Datenbindung"><h3>{finalAvailable ? "Jahresfreigabe bestätigt" : "Vorschau · keine finale Jahresfreigabe"} · {view.year}</h3><div className="wsSummaryLine"><span>{bindingLabel}</span><span>{annualCurrent ? "Jahresauswertung geladen" : year.status === "error" ? "Jahresauswertung nicht verfügbar" : "Jahresauswertung wird geladen"}</span></div></section>
    {fifoWarning && <p role="status" className="wsYearPdfWarning">{fifoWarning}</p>}
    <Tabs name={kind === "tax" ? "Steuerjahresansicht" : "Berichtsansicht"} active={view.tab} onChange={(tab) => set({ tab })} items={kind === "tax" ? [{ id: "guided", label: "Jahresübersicht" }, { id: "details", label: "Belege und Eingabehilfe" }, { id: "expert", label: "Expertenmodus" }] : [{ id: "packages", label: "Berichte und Umfang" }, { id: "evidence", label: "Belegindex" }, { id: "expert", label: "Globale Reportwerkzeuge" }]} />
    <TabPanel name={kind === "tax" ? "Steuerjahresansicht" : "Berichtsansicht"} active={view.tab}>{view.tab !== standard ? <div className="wsTechnical">{technical}</div> : <>
      <ResourceNotice resource={year} label="Jahresauswertung" />
      {kind === "tax" ? <><MethodologySnapshotAction />{current && !current.preview_available ? <Empty title="Für dieses Jahr ist noch keine belastbare berechnete Vorschau bestätigt">Originaldaten und Berechnung prüfen. Bereits vorhandene technische Belege bleiben in der Detailansicht erreichbar.</Empty> : annualCurrent && year.data && (
        <div className="wsTableScroll">
          <table>
            <thead><tr><th>Bereich · {view.year}</th><th>Berechneter Betrag</th></tr></thead>
            <tbody>{[
              ["Private Veräußerungen: Gewinn / Verlust", fifoSubtotal(year.data.realized_gain_loss_eur, pendingFifo)],
              ["Steuerfreie Veräußerungen: Gewinn / Verlust", fifoSubtotal(year.data.tax_free_gain_loss_eur, pendingFifo)],
              ["Rewards / Mining / Staking", money(year.data.rewards_income_eur)],
              ["Derivate: Ergebnis", money(year.data.derivative_pnl_eur)],
              ["Veräußerungserlöse (keine EUR-Auszahlung)", fifoSubtotal(year.data.taxable_disposal_proceeds_eur, pendingFifo)],
              ["Anschaffungskosten", fifoSubtotal(year.data.acquisition_cost_eur, pendingFifo)]
            ].map(([name, value]) => (
              <tr key={name}><td>{name}</td><td>{current?.preview_available ? value : "Prüfgrundlage nicht bestätigt"}</td></tr>
            ))}</tbody>
          </table>
        </div>
      )}
        <div className="wsActionFooter"><button type="button" onClick={() => set({ tab: "details" })}><FileText size={16} /> Belege und Eingabehilfe öffnen</button><button type="button" onClick={() => navigateView("review", { year: view.year })}><ArrowRight size={16} /> Hinweise für dieses Jahr</button><button type="button" onClick={() => navigateView("export", { year: view.year })}><Download size={16} /> Berichte und Umfang prüfen</button></div></>
        : <><div className="wsSummaryLine">Steuerjahr {view.year}. Der Export umfasst das gesamte Jahr.</div><div className="wsReportList"><div><div><strong>Lesende Jahresvorschau</strong><small>HTML · Jahr {view.year}</small></div><a className="wsButton" href={`${API_BASE}/api/v1/tax-years/${view.year}/filing-summary.html`} target="_blank" rel="noreferrer"><FileText size={16} /> Vorschau öffnen</a></div><div><div><strong>{packageLabel}</strong><small>ZIP · Jahr {view.year} · {finalAvailable ? "Jahresfreigabe bestätigt" : "Offene Prüfpunkte im Paket"}</small></div><button type="button" onClick={() => setDownload("zip")}><Download size={16} /> {finalAvailable ? "Paket erstellen / laden" : "Vorschaupaket erstellen / laden"}</button></div><div><div><strong>Jahrescheckliste</strong><small>CSV · Jahr {view.year}</small></div><button type="button" onClick={() => setDownload("csv")}><Download size={16} /> Checkliste laden</button></div><div><div><strong>Globale PDF- und Reportwerkzeuge</strong><small>Berichte für alle Jahre</small></div><button type="button" onClick={() => set({ tab: "expert" })}><ArrowRight size={16} /> Globale Exporte öffnen</button></div></div><TaxYearPdfReports key={view.year} year={view.year} warnings={warnings} /></>}
    </>}</TabPanel>
    {view.tab === standard && <TaxFilingAuditPanel key={view.year} year={view.year} />}
    {download && <ReportDownload key={`${view.year}:${download}`} year={view.year} kind={download} packageLabel={packageLabel} warnings={download === "zip" ? warnings : []} onClose={() => setDownload(null)} />}
  </section>;
}

type FilingReadinessReport = { input_binding_sha256?: string | null; latest_tax_run_id?: string | null; available_years: number[]; ready_years: number[]; conservative_appendix_years: number[]; review_years: number[]; blocked_years: number[]; empty_years: number[] };
type FilingReadinessSnapshot = { available_years?: number[]; status: "available" | "missing" | "invalid"; binding_status?: "current" | "stale" | "unbound" | "missing" | null; generated_at: string; note: string };
type FilingReadinessSnapshotRefresh = { operation_id: string; scope: "available_years" | "years_2021_2025" | "years_2021_2026"; status: "completed" | "stale"; binding_status: "current" | "stale" | "unbound"; completed_at: string; report: FilingReadinessReport; final_approval_granted: false; tax_data_changed: false; external_provider_calls_made: false };

function MethodologySnapshotAction() {
  const snapshot = useResource<FilingReadinessSnapshot>("filing-readiness-snapshot", (signal) => readApi("/api/v1/tax-methodology/bmf-filing-readiness-snapshot", signal));
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<FilingReadinessSnapshotRefresh | null>(null);
  const runningRef = useRef(false);
  const bindingLabels = { current: "Eingangsbindung aktuell", stale: "Eingangsbindung veraltet", unbound: "Eingangsbindung nicht bestätigt", missing: "Prüfstand fehlt" };

  const refresh = async () => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning(true);
    setError("");
    setResult(null);
    try {
      const current = await readApi<Pick<FilingReadinessReport, "input_binding_sha256" | "latest_tax_run_id">>("/api/v1/tax-methodology/bmf-filing-readiness-inputs");
      if (!current.input_binding_sha256) throw new Error("Die aktuelle Eingangsbindung fehlt; es wurde kein Snapshot erzeugt.");
      const created = await readApi<FilingReadinessSnapshotRefresh>(
        "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
        undefined,
        {
          scope: "available_years",
          expected_input_binding_sha256: current.input_binding_sha256,
          expected_latest_tax_run_id: current.latest_tax_run_id ?? null,
        },
      );
      setResult(created);
      window.dispatchEvent(new Event("steuerreport:refresh"));
    } catch (caught) {
      const code = caught instanceof ApiReadError ? caught.code : undefined;
      setError(code === "filing_readiness_inputs_changed"
        ? "Die Eingaben haben sich seit dem gelesenen Prüfstand geändert. Status neu laden und erneut starten."
        : code === "filing_readiness_snapshot_refresh_running"
          ? "Eine andere Erzeugung läuft bereits. Warte auf deren Abschluss und lade den Status erneut."
          : code === "filing_readiness_snapshot_write_failed"
            ? "Speichern fehlgeschlagen. Schreibbarkeit und verfügbaren Speicher im persistenten Anwendungsdatenbereich prüfen."
            : caught instanceof Error ? caught.message : "Der Prüfstand konnte nicht erzeugt werden.");
      window.dispatchEvent(new Event("steuerreport:refresh"));
    } finally {
      runningRef.current = false;
      setRunning(false);
    }
  };

  const binding = snapshot.data?.binding_status ?? (snapshot.data?.status === "missing" ? "missing" : null);
  return <section aria-label="Gebundener BMF-Methoden-Prüfstand">
    <h3>Gebundener BMF-Methoden-Prüfstand</h3>
    <p className="wsSummaryLine">Der neue Prüfstand umfasst alle verfügbaren Steuerjahre ab 2021. Er ist an die Eingaben und den Berechnungslauf gebunden. Die Freigabe zur Abgabe erfolgt je Steuerjahr.</p>
    <p role="status">{snapshot.status === "loading" ? "Gespeicherter Prüfstand wird gelesen" : snapshot.status === "error" ? "Gespeicherter Prüfstand nicht lesbar" : binding ? bindingLabels[binding] : "Eingangsbindung wird geprüft"}{snapshot.data?.generated_at ? ` · geprüft ${timestamp(snapshot.data.generated_at)}` : ""}</p>
    {!!snapshot.data?.available_years?.length && <p>Der gespeicherte Prüfstand umfasst die Jahre {snapshot.data.available_years.join(", ")}.</p>}
    {snapshot.data?.note && <p>{snapshot.data.note}</p>}
    {snapshot.error && <p role="alert" className="error">{snapshot.error}</p>}
    {running && <p role="status">Prüfstand-Erzeugung läuft. Eingaben werden vor und nach dem Schreiben verglichen.</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {result && <p role="status">{result.status === "completed" ? "Prüfstand erstellt und an die aktuellen Eingaben gebunden." : "Prüfstand erstellt. Die Eingaben haben sich währenddessen geändert."} Erfasste Jahre {result.report.available_years.join(", ")}. Vorgang {result.operation_id}, abgeschlossen am {timestamp(result.completed_at)}. {result.report.ready_years.length} bereit, {result.report.conservative_appendix_years.length} mit konservativem Anhang, {result.report.review_years.length} zu prüfen, {result.report.blocked_years.length} blockiert und {result.report.empty_years.length} leer. Keine finale Freigabe.</p>}
    <div className="wsActionFooter"><button type="button" disabled={running} onClick={() => void refresh()}><RefreshCw size={16} />{running ? "Prüfstand wird erzeugt" : "Prüfstand für alle Jahre ab 2021 erneuern"}</button></div>
  </section>;
}

function ReportDownload({ year, kind, packageLabel, warnings, onClose }: { year: string; kind: "zip" | "csv"; packageLabel: string; warnings: readonly string[]; onClose: () => void }) {
  const running = useRef(false);
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  async function saveReport() {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError("");
    try {
      const filename = kind === "zip" ? "evidence-package.zip" : "filing-checklist.csv";
      const response = await fetch(`${API_BASE}/api/v1/export/tax-years/${year}/${filename}`);
      if (!response.ok) {
        const envelope = await response.json().catch(() => undefined);
        throw new Error(envelope?.errors?.[0]?.message ?? `Der Server konnte den Export nicht erstellen (HTTP ${response.status}).`);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `steuerreport-${year}.${kind}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice("Die Datei wurde dem Browser zum Speichern bereitgestellt.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Export fehlgeschlagen.");
    } finally {
      running.current = false;
      setBusy(false);
    }
  }
  return <DetailPanel title={kind === "zip" ? packageLabel : "Jahrescheckliste"} onClose={() => { if (!running.current) onClose(); }}>
    <p>Der Download umfasst das Steuerjahr {year}. Die Bestätigung erteilt keine Freigabe zur steuerlichen Abgabe.</p>
    <ExportWarnings warnings={warnings} />
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="error">{error}</p>}
    <div className="wsActionFooter">
      <button type="button" disabled={busy} onClick={onClose}>{notice ? "Schließen" : "Abbrechen"}</button>
      <button type="button" className="wsPrimary" disabled={busy || !!notice} onClick={() => void saveReport()}>
        <Download size={16} />{busy ? "Datei wird vorbereitet" : warnings.length ? "Trotz Hinweisen herunterladen" : "Bestätigen und herunterladen"}
      </button>
    </div>
  </DetailPanel>;
}
