import { useEffect, useState } from "react";
import { ArrowRight, ClipboardCheck, RefreshCw } from "lucide-react";
import { HelpTip } from "../Help";
import { navigateView, useViewState } from "./view-state";
import { money, priceReference, readApi, timestamp, useDebounced, useResource } from "./resource";
import { ActionConfirm, Badge, Empty, ExactQuantity, label, ListTools, Pager, ResourceNotice, TabPanel, Tabs } from "./Ui";
import { dashboardHistoryPath, dashboardHistoryPoints, dashboardHistoryWindow, dashboardPriceLabels, dashboardPriceState, dashboardValuationState, type DashboardAsset } from "./dashboard-valuation";
import type { SourceList, Status } from "./types";

type Portfolio = { total_value_eur: string; positions: unknown[]; asset_summary: DashboardAsset[]; missing_price_assets: string[]; valuation_coverage_status?: "complete" | "partial" | "empty"; price_selection_diagnostics?: { asset: string; latest_timestamp_quote_count: number }[] };
type Cockpit = { generated_at: string; portfolio_performance: { live_value_eur: string | null; calculated_value_eur: string }; live_reconciliation: { latest_live_snapshot_at: string | null; stored_live_connectors: number; missing_wallets: string[] }; price_coverage: { total_assets: number; priced_assets: number; coverage_pct: string; missing_assets: string[] }; methodology: string };
type History = { points: { date: string; as_of: string; total_value_eur: string; positions_count: number; missing_price_assets: string[] }[]; methodology: string };
export function DashboardWorkspace() {
  const { view, set, search, setSearch, reset } = useViewState("dashboard");
  const q = useDebounced(search).toLocaleLowerCase("de");
  const status = useResource<Status>("dashboard-status:" + view.year, (signal) => readApi(`/api/v1/workspace/status?year=${view.year}`, signal));
  const portfolio = useResource<Portfolio>("dashboard-portfolio", (signal) => readApi("/api/v1/portfolio/snapshot", signal));
  const cockpit = useResource<Cockpit>("dashboard-cockpit", (signal) => readApi("/api/v1/cockpit/summary", signal));
  const sources = useResource<SourceList>("dashboard-sources", (signal) => readApi("/api/v1/workspace/sources", signal));
  const historyWindow = dashboardHistoryWindow(view.historyYear);
  const historyKey = view.tab === "development" && status.data?.year === Number(view.year) && !!status.data.balance_entries && historyWindow
    ? `dashboard-history:${historyWindow.from}:${historyWindow.to}:${historyWindow.openEnd ? "open" : "day-end"}` : null;
  const history = useResource<History>(historyKey,
    (signal) => readApi(dashboardHistoryPath(historyWindow!), signal));
  const [rebuild, setRebuild] = useState(false);
  const basisExists = !!status.data?.balance_entries || !!portfolio.data?.positions.length;
  const calculated = basisExists ? portfolio.data?.total_value_eur : null;
  const valuation = portfolio.data && dashboardValuationState(portfolio.data.asset_summary, portfolio.data.missing_price_assets);
  const coverage = portfolio.data?.valuation_coverage_status;
  const incomplete = coverage ? coverage === "partial" : valuation?.incomplete;
  const priceConflicts = portfolio.data?.asset_summary.filter((row) => row.price_conflict).map((row) => row.asset) ?? [];
  const missingPrices = portfolio.data?.missing_price_assets.filter((asset) => !priceConflicts.includes(asset)) ?? [];
  const quoteCounts = new Map((portfolio.data?.price_selection_diagnostics ?? []).map((row) => [row.asset, row.latest_timestamp_quote_count]));
  const historyPoints = dashboardHistoryPoints(history.data, history.key, historyKey, historyWindow);
  const walletSnapshots = sources.data?.sources.filter((source) => source.live_balance_status) || [];
  const live = !sources.data || walletSnapshots.some((source) => source.live_value_eur == null) ? null : cockpit.data?.portfolio_performance?.live_value_eur;
  const assets = (portfolio.data?.asset_summary || []).filter((row) => !q || row.asset.toLocaleLowerCase("de").includes(q));
  const pages = Math.max(1, Math.ceil(assets.length / view.size)), page = Math.min(view.page, pages);
  useEffect(() => { if (portfolio.status === "ready" && view.tab === "holdings" && view.page !== page) set({ page }, true); }, [page, view.page, portfolio.status, view.tab]);
  const next = status.data?.year === Number(view.year) ? status.data : undefined;
  const actNext = () => { if (next?.next_section === "dashboard") setRebuild(true); else if (next) navigateView(next.next_section, ["tax", "export"].includes(next.next_section) ? { year: view.year } : {}); };
  return <section className="wsPage" aria-label="Portfolioübersicht">
    <ResourceNotice resource={status} label="Arbeitsgrundlage" />
    <div className="wsDashboardLead"><div><span className="wsMuted">Gespeicherter Bewertungsstand · EUR</span><h2>{calculated === null || calculated === undefined ? "Noch keine belastbare Bewertungsbasis" : money(calculated)}</h2><p>{!basisExists || !portfolio.data ? "Ein fehlender Datenstand ist kein bestätigter Nullbestand." : incomplete ? "Unvollständiger gespeicherter Teilwert. Für mindestens eine Position liegt kein verwendbarer Kurs vor." : valuation?.uncertain ? "Gespeicherter Referenzwert, keine aktuelle vollständige Bewertung: Mindestens ein Kurs ist alt, zukünftig oder nicht ausreichend ausgewiesen." : "Gespeicherter Bewertungswert; kein Nachweis vollständiger Quellen oder eines bestätigten Gesamtvermögens."}</p>{missingPrices.length > 0 && <p>Fehlende Kurse: {missingPrices.join(", ")}</p>}{priceConflicts.length > 0 && <p>Widersprüchliche Kurse: {priceConflicts.join(", ")}</p>}{status.data?.calculation_stale && <p>Seit dem letzten Berechnungs-/Steuerlauf liegen neuere Importe vor.</p>}<p>Mengen stammen aus dem Ledger und können gespeicherte Live-Anker enthalten, die Ledger-Mengen ersetzen. Die API weist deren Einsatz nicht für jede Position aus.</p><small>Letzter Berechnungs-/Steuerlauf: {timestamp(status.data?.calculation_at)} · Letzter Import: {timestamp(status.data?.last_import_at)}. Dies sind keine Kurszeitpunkte oder vollständigen Mengenstichtage.</small></div>
      <div className="wsNextAction"><span>Nächster Schritt</span><strong>{next?.next_action || "Voraussetzungen werden geprüft"}</strong><p>{next?.summary || "Noch kein fachliches Ergebnis verfügbar."}</p><button type="button" className="wsPrimary" disabled={!next || status.stale} onClick={actNext}><ArrowRight size={17} /> {next?.next_action || "Wird geprüft"}</button></div></div>
    <ResourceNotice resource={cockpit} label="Bewertungsgrundlagen" /><ResourceNotice resource={portfolio} label="Bestände" /><ResourceNotice resource={sources} label="Gespeicherte Wallet-Bestände" />
    <div className="wsSummaryLine"><span>Gespeicherter Vergleichswert, Kursstand nicht ausgewiesen: <strong>{money(live)}</strong></span><span>Letzter gespeicherter Live-Mengenstand: {timestamp(cockpit.data?.live_reconciliation?.latest_live_snapshot_at)}</span><HelpTip label="Gespeicherte Live-Anker">Gespeicherte API-Bestände können veraltet oder unvollständig sein und Ledger-Mengen im aktuellen Snapshot ersetzen. Der Vergleichswert ist kein bestätigtes Gesamtvermögen und kein Nachweis aktueller Kurse.</HelpTip>
      <span>Kursstände der Bestände: {!portfolio.data ? "Wird geprüft" : portfolio.data.asset_summary.length ? "Je Asset in den Beständen" : "Keine Positionen ausgewiesen"}</span></div>
    {next && <StatusSummary status={next} />}
    {walletSnapshots.length > 0 && !q && <section aria-label="Gespeicherte Wallet-Bestände"><h3>Gespeicherte Wallet-Bestände</h3><p>Gespeicherte Live-Anker können Ledger-Mengen ersetzen. Die hier ausgewiesenen Werte sind gespeicherte Referenzwerte; der Kursstand wird in dieser Übersicht nicht ausgewiesen.</p><div className="wsSimpleList">{walletSnapshots.map((source) => <div key={source.ref}><div><strong>{source.label}</strong><small>{source.live_assets_count} Bestandspositionen · {source.live_unpriced_assets_count || 0} ohne EUR-Bewertung · Mengenstand: {timestamp(source.last_success_at)}</small></div><span>Gespeicherter Referenzwert: {money(source.live_value_eur)}</span><button type="button" onClick={() => navigateView("sources", { detail: source.ref, detailTab: "holdings" })}><ArrowRight size={16} /> Anbieterbestand ansehen</button></div>)}</div></section>}
    <Tabs name="Dashboardarbeitsbereich" active={view.tab} items={[{ id: "holdings", label: "Bestände" }, { id: "sources", label: "Quellen" }, { id: "development", label: "Ledger-Historie" }]} onChange={(tab) => set({ tab, page: 1 })} /><TabPanel name="Dashboardarbeitsbereich" active={view.tab}>
    {view.tab === "holdings" && <><ListTools search={search} onSearch={setSearch} chips={[]} onReset={reset} />{portfolio.data && (assets.length ? <div className="wsTableScroll"><table><thead><tr><th>Asset</th><th>Gespeicherte Menge</th><th>Gespeicherter Bewertungswert</th><th>Kursstand</th></tr></thead><tbody>{assets.slice((page - 1) * view.size, page * view.size).map((row) => {
      const priceState = dashboardPriceState(row);
      const reference = priceReference(row);
      const unvalued = priceState === "missing" || priceState === "conflict";
      const quotes = quoteCounts.get(row.asset) ?? 0;
      const savedAt = priceState === "fiat" ? null : row.priced_at_latest;
      return <tr key={row.asset}>
        <td><button className="wsTextButton" type="button" onClick={() => navigateView("flows", { asset: row.asset, tab: "transactions", page: 1 })}>{row.asset}</button></td>
        <td><ExactQuantity value={row.quantity} /></td>
        <td>{unvalued ? "Nicht bewertet" : money(row.value_eur)}{!unvalued && priceState !== "fiat" && <small>Referenzwert, nicht als aktuell bestätigt</small>}</td>
        <td><span>{dashboardPriceLabels[priceState]}</span>{reference.label !== dashboardPriceLabels[priceState] && <small>{reference.label}</small>}
          <small>{reference.source}</small>
          {(!!row.price_sources?.length || savedAt || (!unvalued && quotes > 1)) && <details><summary>Preisdetails</summary>
            {!!row.price_sources?.length && <p>{row.price_sources.join(", ")}</p>}
            {savedAt && <p>Gespeicherter Zeitstempel im Preisledger {savedAt}</p>}
            {!unvalued && quotes > 1 && <p>{quotes} übereinstimmende Preiszeilen zu diesem Zeitpunkt</p>}
          </details>}
        </td>
      </tr>;
    })}</tbody></table></div> : <Empty title={search ? "Keine passenden Bestände" : !status.data?.owned_sources_count ? "Erste Quelle hinzufügen" : !status.data?.events_count ? "Historie noch nicht importiert" : "Keine bewertbaren Positionen in diesem Datenstand"} filtered={!!search} onReset={reset}>{!search && <button type="button" onClick={() => navigateView(status.data?.owned_sources_count ? "import" : "sources")}>Quellen und Originaldaten prüfen</button>}</Empty>)}{portfolio.data && <Pager total={assets.length} page={page} pages={pages} size={view.size} onPage={(page) => set({ page })} onSize={(size) => set({ size })} />}</>}
    {view.tab === "sources" && <><ResourceNotice resource={sources} label="Eigene Quellen" />{sources.data && (sources.data.sources.length ? <div className="wsSimpleList">{sources.data.sources.map((source) => <div key={source.ref}><div><strong>{source.label}</strong><small>{label(source.value_basis)} · {source.events_count} {source.events_count === 1 ? "Ereignis" : "Ereignisse"}</small></div><span>Gespeicherter Referenzwert, Kursstand nicht ausgewiesen: {money(source.value_eur)}</span><button type="button" onClick={() => navigateView("sources", { detail: source.ref, detailTab: "overview" })}><ArrowRight size={16} /> Details</button></div>)}</div> : <Empty title="Noch keine eigene Quelle eingerichtet"><button type="button" onClick={() => navigateView("sources")}>Quelle hinzufügen</button></Empty>)}</>}
    {view.tab === "development" && <><label>Kalenderjahr der Ledger-Historie <select aria-label="Kalenderjahr der Ledger-Historie" value={view.historyYear} onChange={(event) => set({ historyYear: event.target.value })}>{Array.from({ length: Math.max(0, Math.min(new Date().getUTCFullYear(), 2100) - 1999) }, (_, index) => String(Math.min(new Date().getUTCFullYear(), 2100) - index)).map((year) => <option key={year} value={year}>{year}</option>)}</select></label><p className="wsMuted">Historische Ledger-Bestandswerte zum Tagesende UTC; der heutige Punkt im laufenden Kalenderjahr zeigt den gespeicherten Abfragestichtag. Keine individuelle Kursentwicklung und keine Aussage über Einzahlungen oder Gewinne. Das Kalenderjahr ändert nicht das Steuerjahr.</p>
      {!historyWindow ? <Empty title="Für dieses Kalenderjahr liegt kein gültiges historisches UTC-Zeitfenster vor" /> : !status.data || status.data.year !== Number(view.year) ? null : !status.data.balance_entries ? <Empty title="Für eine Ledger-Historie fehlen berechnete Ledger-Einträge" /> : <><ResourceNotice resource={history} label="Historische Ledgerwerte" />{historyPoints.length ? <div className="wsHistory" aria-label="Historische Ledgerwerte">{historyPoints.map((point) => <div key={point.date}><span>{point.date}{historyWindow.openEnd && point.date === historyWindow.to && <small>Stichtag: {timestamp(point.as_of)}</small>}</span><strong>{point.positions_count === 0 ? "Kein bewerteter Bestand nachgewiesen" : point.missing_price_assets.length ? `Unvollständiger Teilwert: ${money(point.total_value_eur)}` : money(point.total_value_eur)}</strong>{point.missing_price_assets.length > 0 && <Badge tone="warning">Kurse fehlen: {point.missing_price_assets.join(", ")}</Badge>}</div>)}</div> : history.status === "ready" && history.key === historyKey && <Empty title="Keine historischen Ledger-Bewertungspunkte verfügbar" />}</>}
    </>}
</TabPanel>    <details className="wsProgress"><summary>Arbeitsfortschritt und Voraussetzungen</summary><ol>{[
      ["Quellen einrichten", status.data?.owned_sources_count ? "Quelle vorhanden — Zuordnung prüfen" : "Offen", "sources"],
      ["Daten importieren / berechnen", status.data?.calculation_at ? status.data.dimensions.calculation : "Offen", "import"],
      ["Hinweise klären", status.data?.dimensions.review || "Noch nicht geprüft", "review"],
      ["Steuerjahr prüfen", status.data?.dimensions.year || "Noch nicht geprüft", "tax"],
      ["Bericht erstellen", status.data?.dimensions.export || "Noch nicht geprüft", "export"]
    ].map(([name, state, section]) => <li key={name}><span>{name}</span><small>{state}</small><button type="button" onClick={() => navigateView(section, ["tax", "export"].includes(section) ? { year: view.year } : {})}><ArrowRight size={16} /><span className="wsSrOnly">{name} öffnen</span></button></li>)}</ol></details>
    <details className="wsTechnical"><summary>Technische Prüfdetails und zentrale Neuberechnung</summary><button type="button" disabled={!status.data?.events_count || status.stale} onClick={() => setRebuild(true)}><RefreshCw size={16} /> Bestehende Daten neu berechnen</button><pre>{JSON.stringify({ status: status.data, valuation: cockpit.data, methodology: history.data?.methodology }, null, 2)}</pre></details>
    {rebuild && <ActionConfirm title="Bestehende Daten neu berechnen" effect="Die vorhandene Pipeline normalisiert gespeicherte Rohimporte erneut und baut Preis-, Bestands-, Fluss-, FIFO-, Steuer- und Derivate-Auswertungen nach den bestehenden Regeln neu auf. Alle vorhandenen Jahre können betroffen sein. Kein Exchange-Abruf; Rohbelege und unveränderliche Abgabestände bleiben erhalten. Der Vorgang kann länger dauern und bestehende Fachlücken melden." command={async () => { const result = await readApi<{ allow_export?: boolean }>("/api/v1/pipeline/rebuild", undefined, {}); return result.allow_export ? "Berechnung abgeschlossen. Jahresfreigaben und Pflichtbelege bleiben separat zu prüfen." : "Berechnung abgeschlossen; offene Fach-Gates und Belege prüfen."; }} onDone={() => window.dispatchEvent(new Event("steuerreport:refresh"))} onClose={() => setRebuild(false)} />}
  </section>;
}

export function StatusSummary({ status }: { status: Status }) {
  return <section className="wsStatusSummary" aria-label="Zentrale Jahresvoraussetzungen"><div><ClipboardCheck size={18} /><strong>{status.summary}</strong><Badge tone={status.final_available ? "ok" : "warning"}>{status.final_available ? "Vorhandene Freigaben erfüllt" : "Keine finale Jahresfreigabe"}</Badge></div><dl>{Object.entries(status.dimensions).map(([key, value]) => <div key={key}><dt>{{ data: "Datenabdeckung", calculation: "Berechnung", methodology: "Methodenprüfung", review: "Review", year: "Jahresbestätigung", export: "Export" }[key] || key}</dt><dd>{value}</dd></div>)}</dl></section>;
}
