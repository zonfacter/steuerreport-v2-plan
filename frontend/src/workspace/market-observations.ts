export type MarketObservation = {
  asset: string;
  price_eur: string;
  observed_at: string | null;
  fetched_at: string;
  provider_id: string;
  source: string;
  fx_date?: string | null;
};

type ExchangeGap = {
  source: string;
  role: "asset" | "quote_asset" | "fee_asset";
  problem: "original_missing" | "source_mismatch" | "identity_missing" | "migration_unverified";
  count: number;
};

export type MarketObservations = {
  observations: MarketObservation[];
  skipped_reasons?: Record<string, string>;
  exchange_gaps?: Record<string, ExchangeGap[]>;
  exchange_products?: Record<string, { rule: string; sources: string[]; provider_id: string }>;
};

export function marketGapText(gaps?: ExchangeGap[]): string {
  if (!Array.isArray(gaps)) return "";
  const roles = { asset: "Hauptwert", quote_asset: "Gegenwert", fee_asset: "Gebühr" };
  const problems = { original_missing: "Original fehlt oder ist unlesbar", source_mismatch: "Importquelle abweichend oder fehlt", identity_missing: "Token im Original nicht eindeutig belegt", migration_unverified: "Wechsel zum neuen Token-Vertrag nicht belegt" };
  return gaps.map(gap => gap.source + " · " + roles[gap.role] + " × " + gap.count + " · " + problems[gap.problem]).join(" / ");
}

export function marketSkipText(reason?: string): string {
  switch (reason) {
    case "price_mapping_exchange_evidence_missing": return "Börsennachweis unvollständig. Produkt, Netzwerk und mögliche Token-Migration prüfen.";
    case "token_risk_spam_review": return "Spamverdacht prüfen.";
    case "market_identity_unproved": return "Token-Zuordnung nicht belegt oder Netzwerk nicht unterstützt.";
    case "market_identity_conflict": return "Token-Angaben widersprüchlich oder ungültig.";
    case "market_provider_binding_missing": return "Keine sichere Zuordnung für diesen Anbieter und Abrufmodus.";
    case "market_no_position": return "Kein positiver Bestand im Mengenstand.";
    case "market_no_usable_quote": return "Kein neuer verwendbarer Kurs im letzten Abruf. Abrufstatus prüfen.";
    default: return "";
  }
}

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
