import { useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { marketGapText, marketSkipText, type MarketObservations } from "./market-observations";
import { newRequestId } from "../request-id";
import { ApiReadError, readApi } from "./resource";
import { MarketCancel, MarketDestinations, MarketSchedulePanel, ProviderChoice, marketReasons, type MarketProvider } from "./MarketSchedule";

const endpoint = "/api/v1/prices/market-observations";
const sessionKey = "steuerreport:market-observations-pending";
const changeEvent = "steuerreport:market-observations-refresh";
const maxBudget = 12;
const maxAssets = 50;

type MarketRequest = { provider?: "coingecko"; request_id: string; max_requests: number; assets: string[] };
type MarketResult = {
  status: "idle" | "running" | "complete" | "partial" | "interrupted" | "cancelled";
  request_id: string | null;
  observations: unknown[];
  attempted_requests: number;
  skipped_assets: string[];
  skipped_reasons?: Record<string, string>;
  exchange_gaps?: MarketObservations["exchange_gaps"];
  reason: string | null;
};

const errors: Record<string, string> = {
  market_refresh_in_progress: "Ein Marktpreisabruf läuft bereits.",
  market_refresh_rate_limited: "Das Limit für weitere Marktpreisaufträge ist erreicht.",
  market_recovery_required: "Bestätige zunächst den wiederhergestellten Stand unter Tagesabruf und Kursverlauf.",
  market_clock_backwards: marketReasons.market_clock_backwards,
  connection_demo_read_only: "Die Demo erlaubt keine Anbieterabrufe.",
  market_observations_unavailable: "Der Speicher für Marktbeobachtungen ist momentan nicht verfügbar.",
};

function marketResult(data: unknown): MarketResult {
  const value = data as Partial<MarketResult> | null;
  if (!value || typeof value.status !== "string" ||
      !["idle", "running", "complete", "partial", "interrupted", "cancelled"].includes(value.status) ||
      !Array.isArray(value.observations) || !Array.isArray(value.skipped_assets) ||
      !Number.isInteger(value.attempted_requests)) {
    throw new Error("market_observations_response_invalid");
  }
  return value as MarketResult;
}

function readPending(): MarketRequest | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(sessionKey) ?? "null");
    if (value && typeof value.request_id === "string" &&
        /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i.test(value.request_id) &&
        (value.provider === undefined || value.provider === "coingecko") &&
        Number.isInteger(value.max_requests) && value.max_requests >= 1 && value.max_requests <= maxBudget &&
        Array.isArray(value.assets) && value.assets.length <= maxAssets &&
        value.assets.every((asset: unknown) => typeof asset === "string" && asset.length > 0 && asset.length <= 64)) {
      return value;
    }
  } catch { /* Ein Abruf bleibt auch ohne Browserablage möglich. */ }
  return null;
}

function remember(request: MarketRequest | null) {
  try {
    if (request) sessionStorage.setItem(sessionKey, JSON.stringify(request));
    else sessionStorage.removeItem(sessionKey);
  } catch { /* Ein Abruf bleibt auch ohne Browserablage möglich. */ }
}

export function ManualMarketRefresh() {
  const [pending, setPending] = useState(readPending);
  const [provider, setProvider] = useState<MarketProvider>(pending?.provider ?? "defillama");
  const [budget, setBudget] = useState(() => String(pending?.max_requests ?? 4));
  const [assets, setAssets] = useState(() => pending?.assets.join(", ") ?? "");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<MarketResult>();
  const [error, setError] = useState("");
  const running = useRef(false);
  const symbols = [...new Set(assets.split(",").map((asset) => asset.trim().toUpperCase()).filter(Boolean))];
  const limit = Number(budget);
  const valid = Number.isInteger(limit) && limit >= 1 && limit <= maxBudget &&
    symbols.length <= maxAssets && symbols.every((asset) => asset.length <= 64);

  async function refresh() {
    if (running.current || (!pending && !valid)) return;
    const request: MarketRequest = pending ?? {
      request_id: newRequestId(), max_requests: limit, assets: symbols,
      ...(provider === "coingecko" ? { provider } : {}),
    };
    running.current = true;
    setBusy(true);
    setError("");
    setPending(request);
    remember(request);
    try {
      const current = marketResult(await readApi(endpoint + "/refresh", AbortSignal.timeout(90_000), request));
      if (current.request_id !== request.request_id ||
          !["running", "complete", "partial", "interrupted", "cancelled"].includes(current.status)) {
        throw new Error("market_refresh_response_unknown");
      }
      setResult(current);
      if (current.status !== "running") {
        setPending(null);
        remember(null);
      }
      window.dispatchEvent(new Event(changeEvent));
    } catch (failure) {
      const code = failure instanceof ApiReadError ? failure.code : undefined;
      if (!pending && code && ["market_clock_backwards", "market_recovery_required", "connection_demo_read_only",
          "market_refresh_in_progress", "market_refresh_rate_limited"].includes(code)) {
        remember(null);
        setPending(null);
        setError(errors[code]);
        return;
      }
      setError((code && errors[code] ? errors[code] : "Der Abrufstatus ist offen.") +
        " Beim erneuten Anfragen bleiben Kennung und Budget gleich.");
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  return <><section aria-label="Manueller Portfolio-Kursabruf">
    <h3>Manueller Portfolio-Kursabruf</h3>
    <p>Aktualisiert die separaten Marktbeobachtungen für vorhandene Positionen. Die Steuerbewertung behält ihre belegten Kurse.</p>
    <MarketDestinations provider={provider} />
    <div className="wsFilterInputs">
      <ProviderChoice value={provider} onChange={setProvider} disabled={busy || !!pending} />
      <label>HTTP-Budget für Marktbeobachtung
        <input type="number" min="1" max={maxBudget} step="1" value={budget} disabled={busy || !!pending}
          onChange={(event) => setBudget(event.target.value)} />
      </label>
      <label>Asset-Kürzel für Marktbeobachtung (optional)
        <input value={assets} placeholder="z. B. BTC, ETH" maxLength={3249} disabled={busy || !!pending}
          onChange={(event) => setAssets(event.target.value)} />
      </label>
      <button type="button" disabled={busy || (!pending && !valid)} onClick={() => void refresh()}>
        <RefreshCw size={16} /> {busy ? "Kursabruf in Arbeit" : pending ? "Denselben Abruf erneut anfragen" : "Marktkurse abrufen"}
      </button>
    </div>
    {busy && pending && <MarketCancel requestId={pending.request_id} />}
    {!pending && !valid && <p className="wsInlineWarning">Wähle 1 bis {maxBudget} HTTP-Anfragen und höchstens {maxAssets} Asset-Kürzel.</p>}
    {error && <p className="wsInlineWarning" aria-live="polite">{error}</p>}
    {result && <div aria-live="polite">
      {result.status === "running" ? <p>Ein manueller Abruf läuft.</p> : <p>
        {result.observations.length} Marktbeobachtungen · {result.attempted_requests} HTTP-Anfragen
        {result.reason && marketReasons[result.reason] ? ` · ${marketReasons[result.reason]}` : ""}
      </p>}
      {result.skipped_assets.length > 0 && <p style={{ overflowWrap: "anywhere" }}>Offen: {result.skipped_assets.join(", ")}</p>}
      {result.skipped_reasons && result.skipped_assets.length > 0 && <details>
        <summary>Aktuelle Prüfung der offenen Positionen</summary>
        <ul>{result.skipped_assets.map(asset => <li key={asset}>{asset}: {marketSkipText(result.skipped_reasons?.[asset]) || "Abrufstatus prüfen."} {marketGapText(result.exchange_gaps?.[asset])}</li>)}</ul>
      </details>}
    </div>}
  </section>
  <MarketSchedulePanel />
  </>;
}
