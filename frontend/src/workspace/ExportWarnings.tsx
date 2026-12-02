import { AlertTriangle } from "lucide-react";
import { DetailPanel } from "./Ui";

type ExportWarning = { message?: unknown; count?: unknown };

export function exportWarningMessages(warnings: readonly ExportWarning[] = []): string[] {
  const grouped = new Map<string, number>();
  for (const warning of warnings) {
    const message = typeof warning?.message === "string" ? warning.message.trim() : "";
    if (!message) continue;
    const count = typeof warning.count === "number" && Number.isInteger(warning.count) && warning.count > 0
      ? warning.count : 1;
    grouped.set(message, (grouped.get(message) ?? 0) + count);
  }
  return Array.from(grouped, ([message, count]) => count > 1 ? `${message} (${count} Fälle)` : message);
}

export function ExportWarnings({ warnings }: { warnings: readonly string[] }) {
  const items = [...new Set(warnings)];
  if (!items.length) return null;
  return <section className="wsInlineWarning" aria-label="Offene Exporthinweise">
    <strong><AlertTriangle size={16} aria-hidden="true" /> Offene Prüfpunkte</strong>
    <ul>{items.slice(0, 6).map((text) => <li key={text}>{text}</li>)}</ul>
    {items.length > 6 && <details><summary>Weitere Hinweise ({items.length - 6})</summary>
      <ul>{items.slice(6).map((text) => <li key={text}>{text}</li>)}</ul>
    </details>}
  </section>;
}

export function ExportConfirmation({ title, warnings, onConfirm, onClose }: {
  title: string;
  warnings: readonly string[];
  onConfirm: () => void;
  onClose: () => void;
}) {
  return <DetailPanel title={title} onClose={onClose}>
    <p>Der Export ist verfügbar. Die Bestätigung erteilt keine Freigabe zur steuerlichen Abgabe.</p>
    <ExportWarnings warnings={warnings} />
    <div className="wsActionFooter">
      <button type="button" onClick={onClose}>Abbrechen</button>
      <button type="button" className="wsPrimary" onClick={onConfirm}>Trotz Hinweisen exportieren</button>
    </div>
  </DetailPanel>;
}
