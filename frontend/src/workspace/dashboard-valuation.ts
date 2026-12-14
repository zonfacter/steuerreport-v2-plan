export type DashboardAsset = {
  asset: string;
  quantity: string;
  value_eur: string;
  price_status: string;
  price_conflict?: boolean;
  priced_at_latest: string | null;
  price_sources: string[];
};

export type DashboardPriceDiagnostic = {
  asset: string;
  candidate_count?: number;
  future_count?: number;
  nonpositive_count?: number;
  event_quote_count?: number;
  latest_timestamp_conflict?: boolean;
  latest_timestamp_quote_count?: number;
};

export type DashboardPriceState = "fiat" | "fresh" | "old" | "future" | "missing" | "rejected" | "conflict" | "unknown" | "derived";
export type PortfolioPriceCoverage = "complete" | "partial" | "empty";

export function dashboardPriceState(row: DashboardAsset, now = new Date(), diagnostic?: DashboardPriceDiagnostic): DashboardPriceState {
  const sources = row.price_sources || [];
  if (row.asset.toUpperCase() === "EUR" && sources.includes("fiat:EUR")) return "fiat";
  if (row.price_conflict || diagnostic?.latest_timestamp_conflict) return "conflict";
  if (row.price_status === "missing") return diagnostic?.candidate_count ? "rejected" : "missing";
  if (!row.priced_at_latest || !sources.length) return "unknown";
  const value = /(?:Z|[+-]\d\d:\d\d)$/.test(row.priced_at_latest) ? row.priced_at_latest : row.priced_at_latest + "Z";
  const priceTime = Date.parse(value);
  if (!Number.isFinite(priceTime) || !Number.isFinite(now.getTime())) return "unknown";
  if (priceTime > now.getTime()) return "future";
  if (sources.some((source) => source.trim().toLowerCase().startsWith("derived:"))) return "derived";
  if (row.price_status === "stale" || row.price_status === "outdated" || now.getTime() - priceTime >= 4 * 86400000) return "old";
  return row.price_status === "fresh" ? "fresh" : "unknown";
}

export const dashboardPriceLabels: Record<DashboardPriceState, string> = {
  fiat: "EUR-Referenzwert",
  fresh: "Gespeicherter Zeitstempel höchstens 3 volle Tage alt; Anbieterzeit ungeprüft",
  old: "Gespeicherter Kurs veraltet",
  future: "Kurszeitpunkt liegt in der Zukunft",
  missing: "Kurs fehlt",
  rejected: "Keine verwendbare Preiszeile",
  conflict: "Widersprüchliche Kurse zum selben Zeitpunkt",
  unknown: "Kursstand nicht verlässlich ausgewiesen",
  derived: "Abgeleiteter Kurs, unabhängiger Preisnachweis offen"
};

export function dashboardValuationState(assets: DashboardAsset[], missingAssets: string[], now = new Date()) {
  const states = assets.map((asset) => dashboardPriceState(asset, now));
  const incomplete = missingAssets.length > 0 || states.some((state) => state === "missing" || state === "conflict");
  const uncertain = states.some((state) => state !== "fiat");
  return { incomplete, uncertain };
}

export function priceRejectionReasons(diagnostic?: DashboardPriceDiagnostic) {
  return [
    (diagnostic?.future_count ?? 0) > 0 && "Kurszeitpunkt liegt in der Zukunft",
    (diagnostic?.nonpositive_count ?? 0) > 0 && "Kurswert ist null oder negativ",
    (diagnostic?.event_quote_count ?? 0) > 0 && "Kurs aus einer einzelnen Buchung abgeleitet",
  ].filter((reason) => typeof reason === "string");
}

export function isUnvaluedStoredPrice(state: DashboardPriceState) {
  return state === "missing" || state === "rejected" || state === "conflict" || state === "future";
}

export function portfolioStoredPriceSummary(
  assets: DashboardAsset[], missingAssets: string[], reportedCoverage?: PortfolioPriceCoverage,
  now = new Date(), diagnostics: DashboardPriceDiagnostic[] = [],
) {
  const details = new Map(diagnostics.map((row) => [row.asset, row]));
  const assetsByState = new Map<DashboardPriceState, string[]>();
  for (const asset of assets) {
    const state = dashboardPriceState(asset, now, details.get(asset.asset));
    const group = assetsByState.get(state);
    if (group) group.push(asset.asset);
    else assetsByState.set(state, [asset.asset]);
  }
  const counts = new Map([...assetsByState].map(([state, group]) => [state, group.length]));
  const incomplete = reportedCoverage === "partial" || (!reportedCoverage && missingAssets.length > 0)
    || [...counts.keys()].some(isUnvaluedStoredPrice);
  const coverage = !assets.length || reportedCoverage === "empty" ? "empty" : incomplete ? "partial" : "complete";
  const hasValuedAssets = [...counts.keys()].some((state) => !isUnvaluedStoredPrice(state));
  return { coverage, counts, assetsByState, hasValuedAssets };
}

export function dashboardHistoryWindow(year: string, now = new Date(), days = "") {
  if (!Number.isFinite(now.getTime())) return null;
  const today = now.toISOString().slice(0, 10);
  if (days) {
    if (!["7", "30", "90", "365"].includes(days)) return null;
    const start = new Date(now);
    start.setUTCDate(start.getUTCDate() - Number(days) + 1);
    const interval = Number(days) <= 30 ? "day" : days === "90" ? "week" : "month";
    return { from: start.toISOString().slice(0, 10), to: today, openEnd: true, interval };
  }
  if (!/^(20\d{2}|2100)$/.test(year)) return null;
  const currentYear = today.slice(0, 4);
  if (year > currentYear) return null;
  const openEnd = year === currentYear;
  return { from: `${year}-01-01`, to: openEnd ? today : `${year}-12-31`, openEnd };
}

export function dashboardHistoryPath(window: { from: string; to: string; openEnd: boolean; interval?: string }) {
  const interval = window.interval ?? "month";
  const maxPoints = interval === "day" ? "30" : interval === "week" ? "14" : "13";
  const query = new URLSearchParams({ from_date: window.from, interval, max_points: maxPoints });
  if (!window.openEnd) query.set("to_date", window.to);
  return `/api/v1/portfolio/value-history?${query}`;
}

export function dashboardHistoryPoints<T extends { date: string; as_of: string }>(
  data: { points: T[] } | undefined, dataKey: string | undefined, requestedKey: string | null,
  window: { from: string; to: string } | null, now = new Date()
): T[] {
  if (!window || !requestedKey || dataKey !== requestedKey || !Number.isFinite(now.getTime())) return [];
  return (data?.points || []).filter((point) => {
    const asOf = /(?:Z|[+-]\d\d:\d\d)$/.test(point.as_of) ? Date.parse(point.as_of) : NaN;
    return point.date >= window.from && point.date <= window.to && Number.isFinite(asOf)
      && asOf <= now.getTime() && new Date(asOf).toISOString().slice(0, 10) === point.date;
  });
}

/** A missing or partial valuation must break the line, even with a numeric subtotal. */
export function ledgerChartSeries(points: Record<string, unknown>[], now = new Date()) {
  return points.map((point) => {
    const date = String(point.date ?? "");
    const positions = Number(point.positions_count ?? 0);
    const missing = Array.isArray(point.missing_price_assets) ? point.missing_price_assets.length : 0;
    const value = Number(point.total_value_eur);
    const valid = date && date <= now.toISOString().slice(0, 10)
      && /^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(value)
      && point.total_value_eur != null && String(point.total_value_eur).trim() !== "";
    const valued = !!valid && positions > 0 && point.valued_positions_count !== 0;
    return { date, positions, missing, value, valued, complete: valued && missing === 0 };
  });
}
