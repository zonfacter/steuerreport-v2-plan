import { useEffect, useState } from "react";
import { ManualMarketRefresh } from "./ManualMarketRefresh";
import { ArrowRight, ClipboardCheck, RefreshCw } from "lucide-react";
import { HelpTip } from "../Help";
import { navigateView, useViewState } from "./view-state";
import { money, priceReference, readApi, timestamp, useDebounced, useResource } from "./resource";
import { ActionConfirm, Badge, Empty, ExactQuantity, label, ListTools, Pager, ResourceNotice, TabPanel, Tabs } from "./Ui";
import { dashboardHistoryPath, dashboardHistoryPoints, dashboardHistoryWindow, dashboardPriceLabels, dashboardPriceState, dashboardValuationState, isUnvaluedStoredPrice, portfolioStoredPriceSummary, priceRejectionReasons, type DashboardAsset, type DashboardPriceDiagnostic } from "./dashboard-valuation";
import { marketGapText, marketPriceLabels, marketPriceState, marketSkipText, type MarketObservations } from "./market-observations";
import type { SourceList, Status } from "./types";

type Portfolio = { total_value_eur: string; positions: { asset: string; balance_source?: string }[]; unpriced_live_assets?: Record<string, string[]>; asset_summary: DashboardAsset[]; missing_price_assets: string[]; valuation_coverage_status?: "complete" | "partial" | "empty"; price_selection_diagnostics?: DashboardPriceDiagnostic[] };
type Cockpit = { generated_at: string; portfolio_performance: { live_value_eur: string | null; calculated_value_eur: string }; live_reconciliation: { latest_live_snapshot_at: string | null; stored_live_connectors: number; missing_wallets: string[] }; price_coverage: { total_assets: number; priced_assets: number; coverage_pct: string; missing_assets: string[] }; methodology: string };
type History = { points: { date: string; as_of: string; total_value_eur: string; positions_count: number; valued_positions_count?: number | null; missing_price_assets: string[] }[]; methodology: string };
function ExchangeProducts({ data, query }: { data?: MarketObservations; query: string }) {
  // Das Kursjournal kann Produkte außerhalb der Portfolio-Bewertung enthalten.
  const matches = (symbol: string) => symbol.toLocaleLowerCase("de").includes(query);
  const confirmed = Object.entries(data?.exchange_products ?? {}).filter(([key]) => matches(key)).sort(byAsset);
  const pending = Object.entries(data?.exchange_gaps ?? {}).filter(([key]) => matches(key)).sort(byAsset);
  function byAsset([a]: [string, unknown], [b]: [string, unknown]) { return a.localeCompare(b, "de"); }
  if (!confirmed.length && !pending.length) return null;
  return <details className="wsTechnical">
    <summary>Börsenprodukte · {confirmed.length} bestätigt · {pending.length} offen</summary>
    <p>Die Prüfung umfasst auch Produkte außerhalb der Bestandsliste. Sie belegt die Zuordnung für den Kursabruf. Ein aktueller Kurs oder ein zusätzlicher Bestand folgt daraus nicht.</p>
    {pending.length > 0 && <ul>{pending.map(([asset, gaps]) =>
      <li key={asset}><strong>{asset}</strong> · {marketGapText(gaps)}</li>)}</ul>}
    {confirmed.length > 0 && <div className="wsTableScroll"><table aria-label="Bestätigte Börsenprodukte">
      <thead><tr><th>Asset</th><th>Geprüfte Quellen</th><th>Marktkennung</th><th>Regel</th></tr></thead>
      <tbody>{confirmed.map(([asset, product]) => <tr key={asset}>
        <th scope="row">{asset}</th><td>{product.sources.join(" · ")}</td>
        <td style={{ overflowWrap: "anywhere" }}>{product.provider_id}</td><td>{product.rule}</td>
      </tr>)}</tbody>
    </table></div>}
  </details>;
}

export function DashboardWorkspace({ onAvailableTaxYears }: { onAvailableTaxYears: (years: number[]) => void }) {
  const { view, set, search, setSearch, reset } = useViewState("dashboard");
  const q = useDebounced(search).toLocaleLowerCase("de");
  const portfolio = useResource<Portfolio>("dashboard-portfolio", (signal) => readApi("/api/v1/portfolio/snapshot", signal));
  const holdings = view.tab === "holdings";
  const market = useResource<MarketObservations>(holdings && portfolio.data ? "dashboard-market-observations" : null,
    (signal) => readApi("/api/v1/prices/market-observations", signal));
  // Give stored quotes a head start on first paint. Never pause a running annual review on refresh.
  const [started, setStarted] = useState(!holdings);
  const pendingQuotes = holdings && !!portfolio.data?.asset_summary.length && !market.data &&
    (market.status === "initial" || market.status === "loading");
  const waiting = !started && holdings && ((!portfolio.data && portfolio.status !== "error") || pendingQuotes);
  useEffect(() => {
    if (started) return;
    if (!waiting) { setStarted(true); return; }
    if (!pendingQuotes) return;
    const timer = window.setTimeout(() => setStarted(true), 2000);
    return () => window.clearTimeout(timer);
  }, [started, waiting, pendingQuotes]);
  const status = useResource<Status>(waiting ? null : "dashboard-status:" + view.year, (signal) => readApi(`/api/v1/workspace/status?year=${view.year}&include_dashboard_sources=true`, signal));
  const reloadMarket = market.reload;
  useEffect(() => {
    window.addEventListener("steuerreport:market-observations-refresh", reloadMarket);
    return () => window.removeEventListener("steuerreport:market-observations-refresh", reloadMarket);
  }, [reloadMarket]);
  const cockpit = useResource<Cockpit>(waiting ? null : "dashboard-cockpit", (signal) => readApi("/api/v1/cockpit/summary", signal));
  // Only older servers require the complete review task list for the dashboard.
  const currentStatus = status.data?.year === Number(view.year) && !status.stale ? status.data : undefined;
  useEffect(() => {
    if (currentStatus?.available_years) onAvailableTaxYears(currentStatus.available_years);
  }, [currentStatus?.available_years, onAvailableTaxYears]);
  const legacy = currentStatus != null && currentStatus.dashboard_sources == null;
  const sources = useResource<SourceList>(legacy ? "dashboard-sources" : null, (signal) => readApi("/api/v1/workspace/sources", signal));
  const rows = currentStatus?.dashboard_sources ?? (legacy ? sources.data?.sources : undefined);
  const [openedMarket, setOpenedMarket] = useState(false);
  const [utcDay, setUtcDay] = useState(() => new Date().toISOString().slice(0, 10));
  useEffect(() => {
    if (view.tab !== "development") return;
    const at = new Date();
    const midnight = Date.UTC(at.getUTCFullYear(), at.getUTCMonth(), at.getUTCDate() + 1);
    const refresh = () => setUtcDay(new Date().toISOString().slice(0, 10));
    const timer = window.setTimeout(refresh, midnight - at.getTime() + 50);
    window.addEventListener("focus", refresh);
    return () => { window.clearTimeout(timer); window.removeEventListener("focus", refresh); };
  }, [view.tab, utcDay]);
  const historyWindow = dashboardHistoryWindow(view.historyYear, new Date(), view.historyDays);
  const historyKey = view.tab === "development" && status.data?.year === Number(view.year) && !!status.data.balance_entries && historyWindow
    ? `dashboard-history:${view.historyDays || "year"}:${historyWindow.from}:${historyWindow.to}:${historyWindow.openEnd ? "open" : "day-end"}` : null;
  const history = useResource<History>(historyKey,
    (signal) => readApi(dashboardHistoryPath(historyWindow!), signal));
  const [rebuild, setRebuild] = useState(false);
  const basisExists = !!status.data?.balance_entries || !!portfolio.data?.positions.length;
  const now = new Date();
  const valuation = portfolio.data && dashboardValuationState(portfolio.data.asset_summary, portfolio.data.missing_price_assets, now);
  const diagnostics = portfolio.data?.price_selection_diagnostics ?? [];
  const diagnosticsByAsset = new Map(diagnostics.map((row) => [row.asset, row]));
  const savedPrices = portfolio.data && portfolioStoredPriceSummary(
    portfolio.data.asset_summary, portfolio.data.missing_price_assets, portfolio.data.valuation_coverage_status, now, diagnostics,
  );
  const incomplete = savedPrices?.coverage === "partial";
  const futurePrice = savedPrices?.counts.has("future");
  const calculated = basisExists && savedPrices?.hasValuedAssets && !futurePrice ? portfolio.data?.total_value_eur : null;
  const unverified = Object.entries(portfolio.data?.unpriced_live_assets ?? {});
  const quantitySources = new Map<string, Set<string>>();
  for (const { asset, balance_source: source } of portfolio.data?.positions ?? []) {
    if (!source) continue;
    const entries = quantitySources.get(asset) ?? new Set<string>();
    entries.add(source === "ledger" ? "Ledger" : `Gespeicherter Live-Anker · ${source}`);
    quantitySources.set(asset, entries);
  }
  const observedByAsset = new Map((market.data?.observations ?? []).map((row) => [row.asset, row]));
  const historyPoints = dashboardHistoryPoints(history.data, history.key, historyKey, historyWindow);
  const walletSnapshots = rows?.filter((source) => source.live_balance_status) || [];
  const live = !rows || walletSnapshots.some((source) => source.live_value_eur == null) ? null : cockpit.data?.portfolio_performance?.live_value_eur;
  const assets = (portfolio.data?.asset_summary || []).filter((row) => !q || row.asset.toLocaleLowerCase("de").includes(q));
  const pages = Math.max(1, Math.ceil(assets.length / view.size)), page = Math.min(view.page, pages);
  useEffect(() => { if (portfolio.status === "ready" && view.tab === "holdings" && view.page !== page) set({ page }, true); }, [page, view.page, portfolio.status, view.tab]);
  const next = status.data?.year === Number(view.year) ? status.data : undefined;
  const actNext = () => { if (next?.next_section === "dashboard") setRebuild(true); else if (next) navigateView(next.next_section, ["tax", "export"].includes(next.next_section) ? { year: view.year } : {}); };
  return <section className="wsPage" aria-label="Portfolioübersicht">
    <ResourceNotice resource={status} label="Arbeitsgrundlage" />
    <div className="wsDashboardLead"><div><span className="wsMuted">Gespeicherter Bewertungsstand · EUR</span><h2>{futurePrice ? "Bewertung zur Prüfung" : calculated === null || calculated === undefined ? "Noch keine belastbare Bewertungsbasis" : money(calculated)}</h2><p>{!basisExists || !portfolio.data ? "Ein fehlender Datenstand ist kein bestätigter Nullbestand." : incomplete && savedPrices?.hasValuedAssets ? "Unvollständiger gespeicherter Teilwert. Die Summe umfasst die bewerteten Positionen." : incomplete ? "Für die ausgewiesenen Positionen fehlt eine verwendbare Bewertungsgrundlage." : valuation?.uncertain ? "Gespeicherter Referenzwert. Kursstand und Marktbeobachtungen werden je Asset ausgewiesen." : "EUR-Bestand zum gespeicherten Mengenstand."}</p>{([
      ["missing", "Fehlende Kurse"], ["future", "Zukünftige Kurszeitpunkte"], ["old", "Veraltete gespeicherte Kurse"], ["conflict", "Widersprüchliche Kurse"],
      ["rejected", "Keine verwendbare Preiszeile"], ["unknown", "Unklarer gespeicherter Kursstand"]
    ] as const).map(([state, name]) => {
      const assets = savedPrices?.assetsByState.get(state);
      return assets?.length ? <p key={state}>{name}: {assets.join(", ")}</p> : null;
    })}{status.data?.calculation_stale && <p>Seit dem letzten Berechnungs-/Steuerlauf liegen neuere Importe vor.</p>}<p>Mengen stammen aus dem Ledger und können gespeicherte Live-Anker enthalten, die Ledger-Mengen ersetzen. Die Mengenquelle steht bei der jeweiligen Position.</p><small>Letzter Berechnungs-/Steuerlauf: {timestamp(status.data?.calculation_at)} · Letzter Import: {timestamp(status.data?.last_import_at)}. Dies sind keine Kurszeitpunkte oder vollständigen Mengenstichtage.</small></div>
      <div className="wsNextAction"><span>Nächster Schritt</span><strong>{next?.next_action || "Voraussetzungen werden geprüft"}</strong><p>{next?.summary || "Noch kein fachliches Ergebnis verfügbar."}</p><button type="button" className="wsPrimary" disabled={!next || status.stale} onClick={actNext}><ArrowRight size={17} /> {next?.next_action || "Wird geprüft"}</button></div></div>
    <ResourceNotice resource={cockpit} label="Bewertungsgrundlagen" /><ResourceNotice resource={portfolio} label="Bestände" />{legacy && <ResourceNotice resource={sources} label="Gespeicherte Wallet-Bestände" />}
    <div className="wsSummaryLine"><span>Gespeicherter Vergleichswert, Kursstand nicht ausgewiesen: <strong>{money(live)}</strong></span><span>Letzter gespeicherter Live-Mengenstand: {timestamp(cockpit.data?.live_reconciliation?.latest_live_snapshot_at)}</span><HelpTip label="Gespeicherte Live-Anker">Gespeicherte API-Bestände können veraltet oder unvollständig sein und Ledger-Mengen im aktuellen Snapshot ersetzen. Der Vergleichswert ist kein bestätigtes Gesamtvermögen und kein Nachweis aktueller Kurse.</HelpTip>
      <span>Kursstände der Bestände: {!portfolio.data ? "Wird geprüft" : portfolio.data.asset_summary.length ? "Je Asset in den Beständen" : "Keine Positionen ausgewiesen"}</span></div>
    {unverified.length > 0 && <aside aria-label="Ungeprüfte Wallet-Symbole" className="wsSummaryLine">
      <strong>Weitere Live-Symbole ohne Buchung und Kurs</strong>
      <span>Außerhalb der Bewertung. Bitte die Herkunft prüfen, da auch unerwünschte Token möglich sind.</span>
      {unverified.map(([source, symbols]) => <span key={source}>{source} · {symbols.join(", ")}</span>)}
      <button type="button" onClick={() => navigateView("portfolio", { tab: "reconciliation" })}>Mit Quellen abgleichen</button>
    </aside>}
    {next && <StatusSummary status={next} />}
    {walletSnapshots.length > 0 && !q && <section aria-label="Gespeicherte Wallet-Bestände"><h3>Gespeicherte Wallet-Bestände</h3><p>Gespeicherte Live-Anker können Ledger-Mengen ersetzen. Die hier ausgewiesenen Werte sind gespeicherte Referenzwerte; der Kursstand wird in dieser Übersicht nicht ausgewiesen.</p><div className="wsSimpleList">{walletSnapshots.map((source) => <div key={source.ref}><div><strong>{source.label}</strong><small>{source.live_assets_count} Bestandspositionen · {source.live_unpriced_assets_count || 0} ohne EUR-Bewertung · Mengenstand: {timestamp(source.last_success_at)}</small></div><span>Gespeicherter Referenzwert: {money(source.live_value_eur)}</span><button type="button" onClick={() => navigateView("sources", { detail: source.ref, detailTab: "holdings" })}><ArrowRight size={16} /> Anbieterbestand ansehen</button></div>)}</div></section>}
    <Tabs name="Dashboardarbeitsbereich" active={view.tab} items={[{ id: "holdings", label: "Bestände" }, { id: "sources", label: "Quellen" }, { id: "development", label: "Ledger-Historie" }]} onChange={(tab) => set({ tab, page: 1 })} /><TabPanel name="Dashboardarbeitsbereich" active={view.tab}>
    {view.tab === "holdings" && <><ListTools search={search} onSearch={setSearch} chips={[]} onReset={reset} />
      <details className="wsTechnical" onToggle={(event) => { if (event.currentTarget.open) setOpenedMarket(true); }}>
        <summary>Marktkurse aktualisieren und Tagesabruf einstellen</summary>
        {openedMarket && <ManualMarketRefresh />}
      </details>
      {!market.stale && <ExchangeProducts data={market.data} query={q} />}
      {portfolio.data?.asset_summary.length ? <><div className="wsSummaryLine"><span>Marktbeobachtungen sind Kurse je Einheit und werden separat vom gespeicherten Bewertungswert angezeigt.</span><button type="button" onClick={() => navigateView("portfolio", { tab: "prices" })}>Zum manuellen Kursabruf</button></div><ResourceNotice resource={market} label="Marktbeobachtungen" /></> : null}
      {portfolio.data && (assets.length ? <div className="wsTableScroll"><table><thead><tr><th>Asset</th><th>Gespeicherte Menge</th><th>Gespeicherter Bewertungswert</th><th>Gespeicherter Kursstand</th><th>Marktbeobachtung</th></tr></thead><tbody>{assets.slice((page - 1) * view.size, page * view.size).map((row) => {
      const diagnostic = diagnosticsByAsset.get(row.asset);
      const priceState = dashboardPriceState(row, now, diagnostic);
      const reference = priceReference(row);
      const unvalued = isUnvaluedStoredPrice(priceState);
      const reasons = priceState === "rejected" ? priceRejectionReasons(diagnostic) : [];
      const quotes = diagnostic?.latest_timestamp_quote_count ?? 0;
      const savedAt = priceState === "fiat" ? null : row.priced_at_latest;
      const observed = observedByAsset.get(row.asset.toUpperCase());
      const marketState = marketPriceState(observed, now);
      const symbol = row.asset.toUpperCase();
      const product = market.data?.exchange_products?.[symbol];
      const gaps = market.data?.exchange_gaps?.[symbol];
      const skipText = marketSkipText(market.data?.skipped_reasons?.[symbol]);
      return <tr key={row.asset}>
        <td><button className="wsTextButton" type="button" onClick={() => navigateView("flows", { asset: row.asset, tab: "transactions", page: 1 })}>{row.asset}</button></td>
        <td><ExactQuantity value={row.quantity} />
          <small>{[...(quantitySources.get(row.asset) ?? [])].join(" · ") || "Mengenquelle nicht ausgewiesen"}</small>
        </td>
        <td>{unvalued ? "Nicht bewertet" : money(row.value_eur)}{!unvalued && priceState !== "fiat" && <small>Referenzwert, nicht als aktuell bestätigt</small>}</td>
        <td><span>{dashboardPriceLabels[priceState]}</span>
          {reasons.map((reason) => <small key={reason}>{reason}</small>)}
          {!unvalued && reference.label !== dashboardPriceLabels[priceState] && <small>{reference.label}</small>}
          {!unvalued && <small>{reference.source}</small>}
          {(!!row.price_sources?.length || savedAt || (!unvalued && quotes > 1)) && <details><summary>Preisdetails</summary>
            {!!row.price_sources?.length && <p>{row.price_sources.join(", ")}</p>}
            {savedAt && <p>Gespeicherter Zeitstempel im Preisledger {savedAt}</p>}
            {!unvalued && quotes > 1 && <p>{quotes} übereinstimmende Preiszeilen zu diesem Zeitpunkt</p>}
          </details>}
        </td>
        <td>{row.asset.toUpperCase() === "EUR" ? "Fester EUR-Wert" : observed ? <>
          {marketState !== "future" && <div><ExactQuantity value={observed.price_eur} /> EUR je Einheit</div>}
          <small>{marketPriceLabels[marketState]}</small>
          {observed.source === "coingecko:frankfurter" && <div>
            <a href="https://www.coingecko.com/en/api" target="_blank" rel="noreferrer">Powered by CoinGecko</a>
          </div>}
          <details><summary>Marktpreisdetails</summary>
            <p>Kurszeit beim Anbieter: {timestamp(observed.observed_at)}</p>
            <p>Abrufzeit: {timestamp(observed.fetched_at)}</p>
            <p>{observed.source} · {observed.provider_id}</p>
            {observed.fx_date && <p>EUR-Wechselkurs vom {observed.fx_date}</p>}
          </details>
        </> : market.status === "ready" ? marketPriceLabels.missing
          : market.status === "error" ? "Marktbeobachtungen nicht verfügbar" : "Marktbeobachtungen werden geladen"}
          {product && <details><summary>Börsenprodukt geprüft</summary>
            <p>{product.sources.join(" · ")}</p>
            <p>Marktkennung {product.provider_id}</p>
            <p>Regel {product.rule} · Nur für Marktkurse</p>
          </details>}
          {skipText && <small>Letzter Abruf offen · Aktuelle Prüfung: {skipText} {marketGapText(gaps)}</small>}
        </td>
      </tr>;
    })}</tbody></table></div> : <Empty title={search ? "Keine passenden Bestände" : !status.data?.owned_sources_count ? "Erste Quelle hinzufügen" : !status.data?.events_count ? "Historie noch nicht importiert" : "Keine bewertbaren Positionen in diesem Datenstand"} filtered={!!search} onReset={reset}>{!search && <button type="button" onClick={() => navigateView(status.data?.owned_sources_count ? "import" : "sources")}>Quellen und Originaldaten prüfen</button>}</Empty>)}{portfolio.data && <Pager total={assets.length} page={page} pages={pages} size={view.size} onPage={(page) => set({ page })} onSize={(size) => set({ size })} />}</>}
    {view.tab === "sources" && <>{rows && (rows.length ? <div className="wsSimpleList">{rows.map((source) => <div key={source.ref}><div><strong>{source.label}</strong><small>{label(source.value_basis)} · {source.events_count} {source.events_count === 1 ? "Ereignis" : "Ereignisse"}</small></div><span>Gespeicherter Referenzwert, Kursstand nicht ausgewiesen: {money(source.value_eur)}</span><button type="button" onClick={() => navigateView("sources", { detail: source.ref, detailTab: "overview" })}><ArrowRight size={16} /> Details</button></div>)}</div> : <Empty title="Noch keine eigene Quelle eingerichtet"><button type="button" onClick={() => navigateView("sources")}>Quelle hinzufügen</button></Empty>)}</>}
    {view.tab === "development" && <>
      <div className="wsSummaryLine">
        <label>Zeitraum <select aria-label="Zeitraum der Ledger-Historie" value={view.historyDays}
          onChange={(event) => set({ historyDays: event.target.value })}>
          <option value="">Kalenderjahr</option>
          {[7, 30, 90, 365].map((days) => <option key={days} value={days}>Letzte {days} Tage</option>)}
        </select></label>
        {!view.historyDays && <label>Kalenderjahr der Ledger-Historie <select aria-label="Kalenderjahr der Ledger-Historie"
          value={view.historyYear} onChange={(event) => set({ historyYear: event.target.value })}>
          {Array.from({ length: Math.max(0, Math.min(now.getUTCFullYear(), 2100) - 1999) },
            (_, index) => String(Math.min(now.getUTCFullYear(), 2100) - index))
            .map((year) => <option key={year} value={year}>{year}</option>)}
        </select></label>}
        {historyWindow && <span>{historyWindow.from} bis {historyWindow.to} · {historyWindow.interval === "day"
          ? "täglich" : historyWindow.interval === "week" ? "wöchentlich" : "monatlich"} · UTC</span>}
      </div>
      <p className="wsMuted">Historische Ledger-Bestandswerte zum Tagesende UTC. Der heutige Punkt zeigt den Abfragezeitpunkt.
        Ein fehlender Kurs bleibt offen. Der Verlauf zeigt keine individuelle Kursentwicklung und keine Gewinne.
        Das Kalenderjahr ändert nicht das Steuerjahr.</p>
      {!historyWindow ? <Empty title="Kein gültiges historisches UTC-Zeitfenster" />
        : !status.data || status.data.year !== Number(view.year) ? null
        : !status.data.balance_entries ? <Empty title="Für eine Ledger-Historie fehlen berechnete Ledger-Einträge" />
        : <>
          <ResourceNotice resource={history} label="Historische Ledgerwerte" />
          {historyPoints.length ? <div className="wsHistory" aria-label="Historische Ledgerwerte">
            {historyPoints.map((point) => <div key={point.date}>
              <span>{point.date}{historyWindow.openEnd && point.date === historyWindow.to &&
                <small>Stichtag: {timestamp(point.as_of)}</small>}</span>
              <strong>{point.positions_count === 0 ? "Kein bewerteter Bestand nachgewiesen"
                : point.valued_positions_count === 0 ? "Keine Position bewertbar"
                : point.missing_price_assets.length ? `Unvollständiger Teilwert: ${money(point.total_value_eur)}`
                : money(point.total_value_eur)}</strong>
              {point.missing_price_assets.length > 0 &&
                <Badge tone="warning">Kurse fehlen: {point.missing_price_assets.join(", ")}</Badge>}
            </div>)}
          </div> : history.status === "ready" && history.key === historyKey &&
            <Empty title="Keine historischen Ledger-Bewertungspunkte verfügbar" />}
        </>}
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
