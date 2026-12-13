export type MarketObservation = {
  asset: string;
  price_eur: string;
  observed_at: string | null;
  fetched_at: string;
  provider_id: string;
  source: string;
  fx_date?: string | null;
};

export type MarketObservations = { observations: MarketObservation[] };

const MAX_MARKET_AGE_MS = 72 * 60 * 60 * 1000;

export const marketPriceLabels = {
  missing: "Keine Marktbeobachtung gespeichert",
  recent: "Marktkurs höchstens 72 Stunden alt",
  stale: "Marktkurs veraltet",
  future: "Marktkurszeit liegt in der Zukunft",
  unknown: "Anbieter-Kurszeit unbekannt",
};

export function marketPriceState(row?: MarketObservation, now = new Date()): keyof typeof marketPriceLabels {
  if (!row) return "missing";
  if (!row.observed_at || !/(?:Z|[+-]\d\d:\d\d)$/.test(row.observed_at)) return "unknown";
  const observed = Date.parse(row.observed_at);
  const elapsed = now.getTime() - observed;
  if (!Number.isFinite(elapsed)) return "unknown";
  if (elapsed < 0) return "future";
  return elapsed > MAX_MARKET_AGE_MS ? "stale" : "recent";
}
