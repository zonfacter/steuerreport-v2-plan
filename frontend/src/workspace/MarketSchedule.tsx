import "./market-schedule.css";
import { useEffect, useState } from "react";
import { ApiReadError, canonicalDecimal, readApi, timestamp, useResource } from "./resource";
import { marketPriceLabels, marketPriceState, type MarketObservation } from "./market-observations";

const endpoint = "/api/v1/prices/market-observations";
const changeEvent = "steuerreport:market-observations-refresh";

export const marketReasons: Record<string, string> = {
  market_budget_exhausted: "Das HTTP-Budget ist ausgeschöpft.",
  market_provider_unavailable: "Ein Anbieter war nicht erreichbar oder hat die Anfrage abgelehnt.",
  market_quotes_incomplete: "Ein Teil der Kurse konnte nicht belegt werden.",
  market_no_eligible_assets: "Für diese Auswahl gibt es keine eindeutig zugeordneten Positionen.",
  market_run_interrupted: "Der Abruf wurde unterbrochen.",
  market_run_cancelled: "Der Abruf wurde abgebrochen. Bereits versandte Anfragen zählen zum Budget.",
  market_clock_backwards: "Die Systemzeit liegt vor dem gespeicherten Stand. Bitte die Hostuhr prüfen.",
  market_history_full: "Im lokalen Verlauf ist kein Platz für eine weitere Kursreihe.",
};

const errors: Record<string, string> = {
  market_refresh_in_progress: "Ein Abruf läuft bereits. Warte auf den Abschluss oder brich ihn ab.",
  market_revision_conflict: "Der Zeitplan hat sich geändert. Lade die Einstellungen neu.",
  market_recovery_required: "Lade den Stand neu und bestätige die Wiederaufnahme.",
  market_run_finished: "Dieser Abruf ist nicht mehr aktiv.",
  market_clock_backwards: marketReasons.market_clock_backwards,
  connection_demo_read_only: "Die Demo erlaubt keine Änderung.",
};
const statusLabels = {
  idle: "bereit", running: "läuft", complete: "abgeschlossen", partial: "unvollständig",
  interrupted: "unterbrochen", cancelled: "abgebrochen",
};

export type MarketProvider = "defillama" | "coingecko";
const providers: Record<MarketProvider, string> = { defillama: "DefiLlama", coingecko: "CoinGecko" };

export function ProviderChoice({ value, onChange, disabled, daily }: {
  value: MarketProvider; onChange: (provider: MarketProvider) => void; disabled?: boolean; daily?: boolean;
}) {
  return <label>{daily ? "Kursanbieter für den Tagesabruf" : "Kursanbieter für den Einzelabruf"}
    <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as MarketProvider)}>
      <option value="defillama">DefiLlama</option>
      <option value="coingecko">CoinGecko</option>
    </select>
  </label>;
}

export function MarketDestinations({ provider }: { provider: MarketProvider }) {
  return <p>{providers[provider]} erhält die zugeordneten Kurs-IDs, Frankfurter die USD/EUR-Abfrage.
    {provider === "coingecko" && <> CoinGecko wird nur für belegte native Coins ohne API-Schlüssel angefragt.
      Der Zugang kann eingeschränkt sein. Beachte die <a target="_blank" rel="noreferrer"
        href="https://www.coingecko.com/en/api_terms">Nutzungsbedingungen</a> für gespeicherte Kurse.</>}
    {" "}Bei Fehlern wechselt die Anwendung den Anbieter nicht.</p>;
}

type Settings = {
  enabled: boolean;
  time_local: string;
  timezone: string;
  provider: MarketProvider;
  max_requests: number;
  daily_limit: number;
  assets: string[];
};
type Schedule = {
  settings: Settings;
  revision: string | null;
  next_run_at: string | null;
  last_scheduled_at: string | null;
  recovery_key: string | null;
  clock_backwards: boolean;
  budget_day: string;
  requests_today: number;
  latest_run: {
    provider: MarketProvider;
    trigger: "manual" | "daily";
    request_id: string;
    status: keyof typeof statusLabels;
    reason: string | null;
    started_at: string;
    attempted_requests: number;
  } | null;
};
type HistoryRow = MarketObservation & { provider: MarketProvider; trigger: "manual" | "daily"; price_usd: string; usd_eur: string };
type History = { from_date: string; through_date: string; observations: HistoryRow[] };

function message(error: unknown): string {
  return (error instanceof ApiReadError && error.code && errors[error.code]) ||
    "Der Auftrag konnte nicht bestätigt werden. Prüfe den gespeicherten Stand.";
}

function formatSlot(at: string, zone: string): string {
  try {
    return new Intl.DateTimeFormat("de-DE", { dateStyle: "medium", timeStyle: "long", timeZone: zone }).format(new Date(at));
  } catch {
    return at;
  }
}

function validTimezone(zone: string) {
  try {
    new Intl.DateTimeFormat("de-DE", { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

export function MarketCancel({ requestId }: { requestId: string }) {
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState("");
  async function cancel() {
    setSubmitted(true);
    setError("");
    try {
      await readApi(endpoint + "/cancel", AbortSignal.timeout(15_000), { request_id: requestId });
    } catch (failure) {
      setError(message(failure));
      setSubmitted(false);
    }
    window.dispatchEvent(new Event(changeEvent));
  }
  return <div>
    <button type="button" disabled={submitted} onClick={() => void cancel()}>Marktpreisabruf abbrechen</button>
    {submitted && <p aria-live="polite">Abbruch angefordert. Eine laufende Anfrage kann noch enden.</p>}
    {error && <p className="wsInlineWarning" aria-live="polite">{error}</p>}
  </div>;
}

export function MarketSchedulePanel() {
  const [open, setOpen] = useState(false);
  const [saved, setSaved] = useState("");
  const schedule = useResource<Schedule>(open ? "market-schedule" : null, (signal) => readApi(endpoint + "/schedule", signal));
  const reload = schedule.reload;
  const data = schedule.data;
  const run = data?.latest_run;
  useEffect(() => {
    if (!open) return;
    window.addEventListener(changeEvent, reload);
    const timer = window.setInterval(reload, run?.status === "running" ? 2_000 : 60_000);
    return () => { window.removeEventListener(changeEvent, reload); window.clearInterval(timer); };
  }, [open, reload, run?.status]);
  return <details className="wsTechnical" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Tagesabruf und Kursverlauf</summary>
    {open && <section className="wsMarketSchedule" aria-label="Marktpreis-Zeitplan">
      <div className="wsMarketHeader">
        <h3>Tägliche Marktbeobachtung</h3>
        <button type="button" onClick={reload}>Stand neu lesen</button>
      </div>
      {schedule.status === "loading" && !data && <p>Der Zeitplan wird gelesen …</p>}
      {(schedule.status === "error" || (schedule.status === "ready" && !data?.settings)) &&
        <p className="wsInlineWarning">Zeitplan nicht verfügbar. Bitte den lokalen Speicher prüfen.</p>}
      {data?.settings && <>
        <p className="wsMarketSummary" aria-live="polite"><strong className={data.clock_backwards || data.recovery_key
          ? "wsBadge warning" : data.settings.enabled ? "wsBadge ok" : "wsBadge"}>{data.clock_backwards || data.recovery_key ? "Pausiert"
          : data.settings.enabled ? "Aktiv" : "Ausgeschaltet"}</strong>
          {data.next_run_at && <> · Nächster Termin {formatSlot(data.next_run_at, data.settings.timezone)}</>}
          <br />{data.requests_today} von {data.settings.daily_limit} HTTP-Anfragen am {data.budget_day} (UTC) reserviert.
        </p>
        {data.clock_backwards && <p className="wsInlineWarning">{marketReasons.market_clock_backwards}</p>}
        {run && <p>Letzter Abruf · {run.trigger === "daily" ? "Zeitplan" : "manuell"} · {providers[run.provider]} · {timestamp(run.started_at)}
          {" · "}{statusLabels[run.status]} · {run.attempted_requests} HTTP-Anfragen
          {run.reason && marketReasons[run.reason] && <> · {marketReasons[run.reason]}</>}</p>}
        {run?.status === "running" && <MarketCancel key={run.request_id} requestId={run.request_id} />}
        <ScheduleForm key={(data.revision ?? "initial") + (data.recovery_key ?? "")} current={data}
          stale={schedule.stale} clearNotice={() => setSaved("")}
          onSaved={(enabled) => { setSaved(enabled ? "Zeitplan gespeichert und aktiviert." : "Zeitplan gespeichert und ausgeschaltet."); reload(); }} />
        {saved && <p className="wsMarketSaved" aria-live="polite">{saved}</p>}
      </>}
      <MarketHistory latestId={run?.status === "running" ? undefined : run?.request_id} />
    </section>}
  </details>;
}

function ScheduleForm({ current, stale, onSaved, clearNotice }: {
  current: Schedule; stale: boolean; onSaved: (enabled: boolean) => void; clearNotice: () => void;
}) {
  const [settings, setSettings] = useState(current.settings);
  const [assets, setAssets] = useState(settings.assets.join(", "));
  const [confirmed, setConfirmed] = useState(false);
  const [recover, setRecover] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const symbols = [...new Set(assets.split(",").map((v) => v.trim().toUpperCase()).filter(Boolean))];
  const zoneOk = validTimezone(settings.timezone);
  const budgetOk = Number.isInteger(settings.daily_limit) && settings.daily_limit >= 1 && settings.daily_limit <= 60 &&
    Number.isInteger(settings.max_requests) && settings.max_requests >= 2 && settings.max_requests <= 12 &&
    (!settings.enabled || settings.max_requests <= settings.daily_limit);
  const assetsOk = symbols.length <= 50 && symbols.every((v) => v.length <= 128);
  const changed = settings !== current.settings && JSON.stringify({ ...settings, assets: symbols }) !== JSON.stringify(current.settings);
  const valid = (changed || !!current.recovery_key) && budgetOk && assetsOk && zoneOk && settings.time_local &&
    (!settings.enabled || (confirmed && !current.clock_backwards)) && (!current.recovery_key || recover);
  function edit(changes: Partial<Settings>) {
    setSettings((old) => ({ ...old, ...changes }));
    setConfirmed(false);
    setError("");
    clearNotice();
  }
  async function save() {
    if (!valid || busy || stale) return;
    setBusy(true);
    setError("");
    try {
      const result = await readApi<Schedule>(endpoint + "/schedule", AbortSignal.timeout(15_000), {
        settings: { ...settings, assets: symbols }, expected_revision: current.revision,
        confirm_external: settings.enabled && confirmed, confirm_recovery: recover ? current.recovery_key : null,
      });
      if (!result?.revision || result.settings?.enabled !== settings.enabled) throw new Error("market_schedule_confirmation_invalid");
      onSaved(result.settings.enabled);
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }
  return <form onSubmit={(event) => { event.preventDefault(); void save(); }}>
    <fieldset disabled={busy} style={{ minWidth: 0 }}>
      <legend>Automatischen Kursabruf einrichten</legend>
      <label className="checkboxLabel"><input type="checkbox" checked={settings.enabled}
        onChange={(e) => edit({ enabled: e.target.checked })} /> Täglich Marktkurse abrufen</label>
      <div className="wsMarketFields">
        <label>Ortszeit<input type="time" required value={settings.time_local}
          onChange={(e) => edit({ time_local: e.target.value })} /></label>
        <label>Zeitzone<input required list="market-timezones" maxLength={80} value={settings.timezone}
          onChange={(e) => edit({ timezone: e.target.value })} /></label>
        <datalist id="market-timezones">
          {["Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "UTC"].map((item) => <option key={item} value={item} />)}
        </datalist>
        <ProviderChoice value={settings.provider} daily onChange={(provider) => edit({ provider })} />
        <label>HTTP-Anfragen je Tagesabruf<input type="number" min={2} max={12} required
          value={settings.max_requests || ""} onChange={(e) => edit({ max_requests: Number(e.target.value) })} /></label>
        <label>Tageslimit für alle Marktbeobachtungen<input type="number" min={1} max={60} required
          value={settings.daily_limit || ""} onChange={(e) => edit({ daily_limit: Number(e.target.value) })} /></label>
        <label>Asset-Kürzel im Zeitplan (optional)<input placeholder="z. B. BTC, ETH" maxLength={6499}
          value={assets} onChange={(e) => { setAssets(e.target.value); edit({}); }} /></label>
      </div>
      <MarketDestinations provider={settings.provider} />
      <p>Ohne Auswahl prüft die Anwendung bis zu 100 positive Positionen mit Originalbeleg.
        Das Tageslimit umfasst manuelle und geplante Abrufe sowie Wiederholungen.
        Verpasste Tage werden nicht nachgeholt.</p>
      {!zoneOk && <p className="wsInlineWarning">Gib eine gültige Zeitzone ein, etwa Europe/Berlin.</p>}
      {!budgetOk && <p className="wsInlineWarning">Wähle 2 bis 12 Anfragen je Lauf und 1 bis 60 pro Tag.
        Ein aktiver Zeitplan muss ins Tageslimit passen.</p>}
      {!assetsOk && <p className="wsInlineWarning">Wähle höchstens 50 Kürzel mit je bis zu 128 Zeichen.</p>}
      {current.recovery_key && <div className="wsInlineWarning">
        <p>Der lokale Stand passt nicht zur letzten Reservierung. Prüfe die wiederhergestellte Kopie und stoppe andere Instanzen.</p>
        <label className="checkboxLabel"><input type="checkbox" checked={recover} onChange={(e) => setRecover(e.target.checked)} />
          Ich bestätige diesen Stand. Das heutige Budget bleibt bis 00:00 UTC gesperrt.</label>
      </div>}
      {settings.enabled && (changed || current.recovery_key) && <label className="checkboxLabel"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
        Ich erlaube den täglichen Abruf bei {providers[settings.provider]} und Frankfurter mit diesen Einstellungen.</label>}
      {(changed || current.recovery_key) && <button type="submit" className="wsPrimary" disabled={!valid || stale || current.latest_run?.status === "running"}>
        {busy ? "Zeitplan wird gespeichert …" : settings.enabled ? "Zeitplan aktivieren" : "Ohne Automatik speichern"}
      </button>}
      {error && <p className="wsInlineWarning" aria-live="polite">{error}</p>}
    </fieldset>
  </form>;
}

function decimal(value: string) {
  return canonicalDecimal(value)?.replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1").replace(".", ",") ?? "–";
}

function MarketHistory({ latestId }: { latestId?: string }) {
  const [days, setDays] = useState("30");
  const [asset, setAsset] = useState("");
  const [provider, setProvider] = useState<MarketProvider>();
  const key = "market-history-" + days + "-" + (latestId ?? "initial");
  const history = useResource<History>(key, (signal) => readApi(endpoint + "/history?days=" + days, signal));
  const reload = history.reload;
  useEffect(() => {
    window.addEventListener(changeEvent, reload);
    return () => window.removeEventListener(changeEvent, reload);
  }, [reload]);
  const data = history.key === key ? history.data : undefined;
  const rows = data?.observations ?? [];
  const assets = [...new Set(rows.map((item) => item.asset))].sort();
  const selected = assets.includes(asset) ? asset : assets[0] ?? "";
  const forAsset = rows.filter((item) => item.asset === selected).reverse();
  const sources = [...new Set(forAsset.map((row) => row.provider))];
  const source = provider && sources.includes(provider) ? provider : sources[0];
  const visible = forAsset.filter((item) => item.provider === source);
  return <section className="wsMarketHistory" aria-label="Gespeicherter Kursverlauf">
    <h3>Gespeicherter Kursverlauf</h3>
    <p>Je UTC-Tag siehst du die letzte belegte Kurszeit. Tage ohne Messung bleiben leer.
      Alle Werte dienen der Portfolioansicht und ändern weder FIFO noch die Steuerberechnung.</p>
    <div className="wsFilterInputs">
      <label>Zeitraum für Marktkurse<select value={days} onChange={(e) => setDays(e.target.value)}>
        {[7, 30, 90].map((n) => <option key={n} value={n}>{n} Tage</option>)}
      </select></label>
      <label>Asset im Kursverlauf<select value={selected} disabled={!assets.length} onChange={(e) => setAsset(e.target.value)}>
        {!assets.length && <option value="">Keine Beobachtung</option>}
        {assets.map((item) => <option key={item} value={item}>{item}</option>)}
      </select></label>
      {sources.length > 1 && <label>Quelle im Kursverlauf<select value={source}
        onChange={(e) => setProvider(e.target.value as MarketProvider)}>
        {sources.map((item) => <option key={item} value={item}>{providers[item]}</option>)}
      </select></label>}
      <button type="button" onClick={reload}>Verlauf neu lesen</button>
    </div>
    {history.status === "error" && <p className="wsInlineWarning">Verlauf nicht verfügbar. Bitte den lokalen Speicher prüfen.</p>}
    {history.status === "loading" && <p>Der Verlauf wird gelesen …</p>}
    {data && history.status === "ready" && (visible.length > 0 ? <>
      <p>{visible.length} {visible.length === 1 ? "Messtag" : "Messtage"} für {selected} bei {providers[source]} · {data.from_date} bis {data.through_date} · {marketPriceLabels[marketPriceState(visible[0])]}</p>
      {source === "coingecko" && <p><a href="https://www.coingecko.com/en/api" target="_blank" rel="noreferrer">Powered by CoinGecko</a></p>}
      <div className="wsTableScroll"><table className="wsPriceRows">
        <caption>Marktbeobachtungen für {selected} · UTC</caption>
        <thead><tr><th>Tag und Kurszeit</th><th>EUR je Einheit</th><th>USD je Einheit</th><th>USD/EUR und FX-Tag</th><th>Abgerufen</th><th>Quelle und Anbieter-ID</th></tr></thead>
        <tbody>{visible.map((row) => <tr key={row.provider_id + row.observed_at}>
          <td data-label="Kurszeit">{row.observed_at && formatSlot(row.observed_at, "UTC")}</td>
          <td data-label="EUR je Einheit">{decimal(row.price_eur)}</td><td data-label="USD je Einheit">{decimal(row.price_usd)}</td>
          <td data-label="USD/EUR und FX-Tag"><span>{decimal(row.usd_eur)}<br />{row.fx_date}</span></td>
          <td data-label="Abgerufen">{formatSlot(row.fetched_at, "UTC")}</td>
          <td data-label="Quelle und Anbieter-ID"><span>{row.source}<br />{row.provider_id}<br />{row.trigger === "daily" ? "Zeitplan" : "Manuell"}</span></td>
        </tr>)}</tbody>
      </table></div>
    </> : <p>Keine belegten Marktbeobachtungen für aktuelle Positionen im gewählten Zeitraum.</p>)}
  </section>;
}
