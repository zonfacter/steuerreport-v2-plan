import { useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { newRequestId } from "../request-id";
import { ApiReadError, readApi, useResource } from "./resource";

const endpoint = "/api/v1/prices/market-observations";
const sessionKey = "steuerreport:market-observations-pending";
const changeEvent = "steuerreport:market-observations-refresh";
const maxBudget = 12;
const maxAssets = 50;

type MarketRequest = { request_id: string; max_requests: number; assets: string[] };
type MarketResult = {
  status: "idle" | "running" | "complete" | "partial" | "interrupted";
  request_id: string | null;
  observations: unknown[];
  attempted_requests: number;
  skipped_assets: string[];
  reason: string | null;
};

const reasons: Record<string, string> = {
  market_budget_exhausted: "Das HTTP-Budget ist ausgeschöpft.",
  market_provider_unavailable: "Der Kurs- oder Wechselkursanbieter war nicht erreichbar.",
  market_quotes_incomplete: "Ein Teil der Kurse konnte nicht belegt werden.",
  market_no_eligible_assets: "Für diese Auswahl gibt es keine eindeutig zugeordneten Positionen.",
  market_run_interrupted: "Der Abruf wurde unterbrochen.",
};
const errors: Record<string, string> = {
  market_refresh_in_progress: "Ein Marktpreisabruf läuft bereits.",
  market_refresh_rate_limited: "Das Limit für weitere Marktpreisaufträge ist erreicht.",
  market_observations_unavailable: "Der Speicher für Marktbeobachtungen ist momentan nicht verfügbar.",
};

function marketResult(data: unknown): MarketResult {
  const value = data as Partial<MarketResult> | null;
  if (!value || typeof value.status !== "string" ||
      !["idle", "running", "complete", "partial", "interrupted"].includes(value.status) ||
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
  const [budget, setBudget] = useState(() => String(pending?.max_requests ?? 4));
  const [assets, setAssets] = useState(() => pending?.assets.join(", ") ?? "");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<MarketResult>();
  const [error, setError] = useState("");
  const running = useRef(false);
  const stored = useResource(endpoint, async (signal) => marketResult(await readApi(endpoint, signal)));
  const visible = result ?? stored.data;
  const symbols = [...new Set(assets.split(",").map((asset) => asset.trim().toUpperCase()).filter(Boolean))];
  const limit = Number(budget);
  const valid = Number.isInteger(limit) && limit >= 1 && limit <= maxBudget &&
    symbols.length <= maxAssets && symbols.every((asset) => asset.length <= 64);

  async function refresh() {
    if (running.current || (!pending && !valid)) return;
    const request = pending ?? { request_id: newRequestId(), max_requests: limit, assets: symbols };
    running.current = true;
    setBusy(true);
    setError("");
    setPending(request);
    remember(request);
    try {
      const current = marketResult(await readApi(endpoint + "/refresh", AbortSignal.timeout(90_000), request));
      if (current.request_id !== request.request_id ||
          !["running", "complete", "partial", "interrupted"].includes(current.status)) {
        throw new Error("market_refresh_response_unknown");
      }
      setResult(current);
      if (current.status !== "running") {
        setPending(null);
        remember(null);
      }
      window.dispatchEvent(new Event(changeEvent));
      stored.reload();
    } catch (failure) {
      const code = failure instanceof ApiReadError ? failure.code : undefined;
      setError((code && errors[code] ? errors[code] : "Der Abrufstatus ist offen.") +
        " Beim erneuten Anfragen bleiben Kennung und Budget gleich.");
      stored.reload();
    } finally {
      running.current = false;
      setBusy(false);
    }
  }

  return <section aria-label="Manueller Portfolio-Kursabruf">
    <h3>Manueller Portfolio-Kursabruf</h3>
    <p>Aktualisiert die separaten Marktbeobachtungen für vorhandene Positionen. Die Steuerbewertung behält ihre belegten Kurse.</p>
    <div className="wsFilterInputs">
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
    {!pending && !valid && <p className="wsInlineWarning">Wähle 1 bis {maxBudget} HTTP-Anfragen und höchstens {maxAssets} Asset-Kürzel.</p>}
    {error && <p className="wsInlineWarning" aria-live="polite">{error}</p>}
    {!error && stored.status === "error" && !visible && <p className="wsInlineWarning">Gespeicherte Marktbeobachtungen sind momentan nicht verfügbar.</p>}
    {visible && visible.status !== "idle" && <div aria-live="polite">
      {visible.status === "running" ? <p>Ein manueller Abruf läuft.</p> : <p>
        {visible.observations.length} Marktbeobachtungen · {visible.attempted_requests} HTTP-Anfragen
        {visible.reason && reasons[visible.reason] ? ` · ${reasons[visible.reason]}` : ""}
      </p>}
      {visible.skipped_assets.length > 0 && <p style={{ overflowWrap: "anywhere" }}>Offen: {visible.skipped_assets.join(", ")}</p>}
    </div>}
  </section>;
}
