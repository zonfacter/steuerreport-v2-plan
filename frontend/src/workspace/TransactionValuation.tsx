import type { ReactNode } from "react";
import { API_BASE } from "../api-base";
import { canonicalDecimal, readApi, timestamp, useResource } from "./resource";
import { Empty, ResourceNotice } from "./Ui";

type ValuationEntry = {
  role: string;
  method: string;
  asset: string;
  quantity: string;
  amount_eur: string | null;
  reference_amount_eur?: string | null;
  unit_price_eur: string | null;
  transaction_asset: string | null;
  transaction_unit_price_eur: string | null;
  allocation: string | null;
  valuation_at: string;
  price_id: string | null;
  price_source: string | null;
  price_reference_at: string | null;
  price_observed_at: string | null;
  price_original_currency: string | null;
  price_original_value: string | null;
  price_origin: string | null;
  fx_rate_to_eur: string | null;
  fx_source: string | null;
  fx_date: string | null;
  source_event_id: string;
  linked_event_id: string | null;
  import_preview_id: string | null;
  source_sha256: string[];
  swap_effect?: "disposal_proceeds" | "acquisition_cost" | null;
  swap_price_basis?: "received" | "given" | "given_fallback" | null;
};

type Valuation = {
  schema_version: "tax-valuation-evidence-v1";
  event_id: string;
  status: "recorded" | "not_recorded";
  recorded_at: string | null;
  run_id: string | null;
  entries: ValuationEntry[];
};

const roles: Record<string, string> = {
  trade_buy: "Kauf", trade_sell: "Verkauf", swap: "Swap",
  fee: "Gebühr", service_swap: "Swap über Dienstleister",
  service_swap_fee: "Gebühr des Dienstleisters", acquisition: "Anschaffung",
};
const methods: Record<string, string> = {
  booked_eur: "EUR-Gegenwert aus der Buchung",
  eur_identity: "Betrag bereits in EUR",
  historical_price: "Historischer Kurspunkt",
  missing_price: "Kein historischer Kurs für diese Bewertung gefunden",
  quantity_only: "Gebührenmenge erfasst, keine separate EUR-Bewertung verwendet",
  receipt_eur: "EUR-Anschaffungswert aus Beleg",
};
const allocations: Record<string, string> = {
  acquisition_cost: "Anschaffungskosten",
  transfer_service: "Auszahlungsgebühr in Kryptowerten. Separat zum Marktwert bewertet.",
  disposal_cost: "Veräußerungskosten",
  net_quote_deduction: "Abzug vom erhaltenen Gegenwert",
  included_in_net_quantity: "In der Nettomenge berücksichtigt",
  review_required: "Fachliche Zuordnung offen",
};
const origins: Record<string, string> = {
  import_snapshot: "Beim Kursimport mit Preis-ID gespeichert",
  source_metadata: "Umrechnung laut gespeicherten Angaben der Kursquelle",
  price_point_only: "Nur Kurspunkt gespeichert",
};
const swapEffects = {
  disposal_proceeds: "Swap · Veräußerungserlös",
  acquisition_cost: "Swap · Anschaffungskosten",
};
const swapPriceBases = {
  received: "Marktkurs des erhaltenen Tokens",
  given: "Marktkurs des abgegebenen Tokens",
  given_fallback: "Marktkurs des abgegebenen Tokens (Ersatzkurs)",
};

function exact(value: string | null, unit: string, fallback = "Nicht belegt") {
  if (typeof value !== "string" || canonicalDecimal(value) === null) return fallback;
  return `${value} ${unit}`;
}

export function TransactionValuation({ eventId }: { eventId: string }) {
  const key = `tax-valuation:${eventId}`;
  const resource = useResource<Valuation>(key, (signal) =>
    readApi(`/api/v1/activity/events/${encodeURIComponent(eventId)}/tax-valuation-evidence`, signal));
  const response = resource.key === key ? resource.data : undefined;
  const data = response?.schema_version === "tax-valuation-evidence-v1"
    && response.event_id === eventId ? response : undefined;

  return <section aria-label="Historischer EUR-Kursnachweis">
    <h3>Historischer EUR-Kursnachweis</h3>
    <ResourceNotice resource={resource} label="Kursnachweis" />
    {response && !data && <p role="alert">Der Kursnachweis passt nicht zu diesem Ereignis.</p>}
    {data?.status === "not_recorded" && <Empty title="Kein Kursnachweis gespeichert">
      Für dieses Ereignis ist im letzten Steuerlauf kein Nachweis hinterlegt. Das kann bei älteren Läufen
      oder Bewegungen ohne EUR-Bewertung vorkommen.
    </Empty>}
    {data?.status === "recorded" && <>
      {data.recorded_at && <p>Steuerlauf vom {timestamp(data.recorded_at)}.</p>}
      {data.entries.map((entry, index) => {
        const receipt = entry.price_id?.startsWith("receipt:") && entry.price_source?.startsWith("crypto.com:exchange:");
        const quantityOnly = entry.method === "quantity_only";
        const feeReference = quantityOnly ? exact(entry.reference_amount_eur ?? null, "EUR", "") : "";
        return <details key={index} open={index === 0}>
          <summary>{entry.swap_effect ? swapEffects[entry.swap_effect] : (roles[entry.role] ?? entry.role)} · {quantityOnly ? "Menge erfasst" : exact(entry.amount_eur, "EUR")}</summary>
          <dl className="wsFacts">
            <Fact label="Bewertungsmethode" value={methods[entry.method] ?? entry.method} />
            {entry.swap_price_basis && <Fact label="Kursseite" value={swapPriceBases[entry.swap_price_basis]} />}
            <Fact label={quantityOnly ? "Gebührenmenge" : "Bewertungsgrundlage"} value={exact(entry.quantity, entry.asset)} />
            {quantityOnly && <Fact label="EUR-Referenzwert zur Einordnung" value={feeReference || "Kein Referenzwert gespeichert"} />}
            {(!quantityOnly || feeReference) && <Fact
              label={quantityOnly ? "Referenzkurs je Einheit" : "EUR je Einheit der Bewertungsgrundlage"}
              value={exact(entry.unit_price_eur, `EUR / ${entry.asset}`)}
            />}
            {entry.transaction_asset && entry.transaction_asset !== entry.asset && <Fact
              label={entry.swap_effect ? `Rechnerischer EUR-Wert je ${entry.transaction_asset}` : "Rechnerischer EUR-Wert je gehandelter Einheit"}
              value={exact(entry.transaction_unit_price_eur, `EUR / ${entry.transaction_asset}`)}
            />}
            <Fact label={quantityOnly ? "Buchungszeitpunkt" : "Bewertungszeitpunkt"} value={timestamp(entry.valuation_at)} />
            {entry.allocation && <Fact label="Gebührenbehandlung" value={allocations[entry.allocation] ?? entry.allocation} />}
            {entry.price_id && <>
              <Fact label="Kursquelle" value={entry.price_source} />
              <Fact label="Preis-ID" value={entry.price_id} />
              <Fact label="Referenzzeit des Kurspunkts" value={entry.price_reference_at && timestamp(entry.price_reference_at)} />
              <Fact label="Beobachtungszeit laut Kursimport" value={entry.price_observed_at && timestamp(entry.price_observed_at)} />
              <Fact label="Herkunft der Kursangaben" value={
                receipt && entry.price_origin === "import_snapshot" ? "Im Crypto.com-Belegpaket gespeichert"
                  : entry.price_origin && origins[entry.price_origin]
              } />
              {entry.price_original_currency && <Fact
                label="Originalkurs"
                value={exact(entry.price_original_value, `${entry.price_original_currency} / ${entry.asset}`)}
              />}
              {entry.fx_rate_to_eur && <>
                <Fact label={quantityOnly ? "Wechselkurs der Referenz" : "Verwendeter Wechselkurs"}
                  value={exact(entry.fx_rate_to_eur, `EUR / ${entry.price_original_currency}`)} />
                <Fact label="FX-Quelle" value={entry.fx_source} />
                <Fact label="FX-Referenztag" value={entry.fx_date} />
              </>}
              {receipt && !entry.import_preview_id && entry.source_sha256.length > 0 && <Fact
                label="Kursnachweise (SHA-256)"
                value={<ul>{entry.source_sha256.map((hash, index) => <li key={hash}>
                  {index === 0 ? "Kursdatei" : "EZB-Wechselkurs"}<br /><code>{hash}</code>
                </li>)}</ul>}
              />}
              {entry.import_preview_id && <Fact label="Preisimport-ID" value={entry.import_preview_id} />}
              {entry.import_preview_id && entry.source_sha256.length > 0 && <Fact label="Originalbelege" value={
                <ul>{entry.source_sha256.map((hash, index) => <li key={hash}>
                  <a href={`${API_BASE}/api/v1/prices/historical/previews/${encodeURIComponent(entry.import_preview_id!)}/evidence/${encodeURIComponent(hash)}`}
                    target="_blank" rel="noreferrer">Originalbeleg {index + 1} öffnen</a>
                  <br /><code>{hash}</code>
                </li>)}</ul>
              } />}
            </>}
            {entry.source_event_id !== eventId && <Fact label="Herkunftsereignis" value={entry.source_event_id} />}
            {entry.linked_event_id && entry.linked_event_id !== eventId && <Fact label="Verknüpftes Ereignis" value={entry.linked_event_id} />}
          </dl>
        </details>;
      })}
    </>}
  </section>;
}

function Fact({ label, value }: { label: string; value: ReactNode }) {
  return <div><dt>{label}</dt><dd style={{ overflowWrap: "anywhere" }}>{value ?? "Nicht belegt"}</dd></div>;
}
