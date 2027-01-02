import { money } from "./resource";

// A missing basis and an explicitly booked zero have different meanings.
export function fifoMoney(value: unknown): string {
  return value === null ? "Bewertung offen" : money(value);
}

export function fifoSubtotal(value: unknown, pending: unknown): string {
  if (!(Number(pending) > 0)) return fifoMoney(value);
  if (value == null || !String(value).trim() || Number(value) === 0) return "Bewertung offen";
  return `Teilsumme ${fifoMoney(value)}`;
}

export function fifoReviewReason(value: unknown): string {
  switch (value) {
    case "fee_at_or_above_receipt": return "Gebühr erreicht oder übersteigt den Zugang";
    case "missing_acquisition_cost": return "Anschaffungskosten offen";
    case "missing_disposal_proceeds": return "Erlös offen";
    case "missing_cost_and_proceeds": return "Anschaffungskosten und Erlös offen";
    default: return String(value ?? "–");
  }
}
