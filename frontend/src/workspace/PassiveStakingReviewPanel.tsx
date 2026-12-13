import { useMemo, useRef, useState } from "react";
import { sha256Bytes } from "../sha256";
import { ApiReadError, money, readApi, timestamp, useResource } from "./resource";
import { ExactQuantity, ResourceNotice } from "./Ui";
import type { ActivityDetail } from "./types";

type StakingReview = {
  event_id: string;
  event_time_utc: string;
  year: number;
  asset: string;
  quantity: string;
  gross_eur: string;
  raw_object_id: string;
  raw_sha256: string;
  input_sha256: string;
  state: "unreviewed" | "confirmed" | "revoked" | "stale";
  decision_id: string | null;
};

const states: Record<StakingReview["state"], string> = {
  unreviewed: "Noch nicht bestätigt",
  confirmed: "Bestätigter Bruttozufluss",
  revoked: "Bestätigung zurückgezogen",
  stale: "Bisherige Bestätigung veraltet. Den aktuellen Beleg erneut prüfen.",
};
const missingEvidence = "passive_staking_evidence_incomplete";
const changedInputs = "passive_staking_inputs_changed";
const isHash = (value: string) => /^[a-f0-9]{64}$/.test(value);

export function PassiveStakingReviewPanel({
  detail, detailReady, reloadDetail,
}: {
  detail: ActivityDetail; detailReady: boolean; reloadDetail: () => void;
}) {
  const { event, raw } = detail;
  const path = `/api/v1/tax/passive-staking/${encodeURIComponent(event.event_id)}`;
  const payload = typeof raw?.payload_json === "string" ? raw.payload_json : null;
  const key = useMemo(() => detailReady ? JSON.stringify([path, event.raw_object_id, payload]) : null,
    [detailReady, path, event.raw_object_id, payload]);
  const review = useResource(key, async (signal) => {
    let candidate: StakingReview;
    try {
      candidate = await readApi<StakingReview>(path, signal);
    } catch (error) {
      if (error instanceof ApiReadError && error.code === missingEvidence) return null;
      throw error;
    }
    if (!candidate || candidate.event_id !== event.event_id ||
        !Object.prototype.hasOwnProperty.call(states, candidate.state) || !isHash(candidate.input_sha256) ||
        !isHash(candidate.raw_sha256)) {
      throw new Error("Die Staking-Prüfdaten sind unvollständig.");
    }
    const rawHash = payload === null ? null : Array.from(
      await sha256Bytes(new TextEncoder().encode(payload)), (value) => value.toString(16).padStart(2, "0"),
    ).join("");
    return {
      candidate,
      originalMatches: typeof raw?.raw_object_id === "string" && candidate.raw_object_id === raw.raw_object_id &&
        candidate.raw_object_id === event.raw_object_id && candidate.raw_sha256 === rawHash,
    };
  });
  const [rationale, setRationale] = useState("");
  const [acknowledged, setAcknowledged] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const commandPending = useRef(false);
  const current = review.status === "ready" && review.key === key ? review.data : undefined;
  const candidate = current?.candidate;
  const acknowledgementKey = candidate && `${candidate.input_sha256}:${candidate.state}`;
  const maySubmit = Boolean(candidate && current?.originalMatches &&
    acknowledged === acknowledgementKey && rationale.trim().length >= 12 && !busy);
  const revoke = candidate?.state === "confirmed";

  async function submit() {
    if (!candidate || !maySubmit || commandPending.current) return;
    commandPending.current = true;
    setBusy(true);
    setError("");
    setMessage("");
    setAcknowledged(undefined);
    try {
      const saved = await readApi<StakingReview>(path, undefined, {
        action: revoke ? "revoke" : "confirm", input_sha256: candidate.input_sha256, rationale: rationale.trim(),
      });
      if (saved?.event_id !== event.event_id || saved.input_sha256 !== candidate.input_sha256 ||
          saved.state !== (revoke ? "revoked" : "confirmed") || !saved.decision_id) {
        throw new Error("Die API hat die Entscheidung nicht eindeutig bestätigt.");
      }
      setRationale("");
      setMessage(revoke ? "Bestätigung wurde zurückgezogen." : "Bestätigung wurde gespeichert.");
      window.dispatchEvent(new Event("steuerreport:refresh"));
    } catch (caught) {
      const code = caught instanceof ApiReadError ? caught.code : undefined;
      setError(code === changedInputs || code === missingEvidence
        ? "Die Grundlage hat sich geändert. Aktuellen Originalbeleg prüfen und erneut ausdrücklich entscheiden."
        : "Speicherstatus unklar. Die Entscheidung wird erneut gelesen.");
      if (code === changedInputs || code === missingEvidence) setRationale("");
      reloadDetail();
      review.reload();
    } finally {
      commandPending.current = false;
      setBusy(false);
    }
  }

  return <section aria-label="Passives Staking prüfen">
    <h3>Passives Staking prüfen</h3>
    {!detailReady && <p role="status">Ereignis und Originalbeleg werden gelesen.</p>}
    {detailReady && <ResourceNotice resource={review} label="Staking-Nachweis" />}
    {current === null && <p role="status" className="wsInlineWarning">
      Eine Bestätigung setzt die Originalzeile, eine positive EUR-Quote und ein passendes eindeutiges Anschaffungslos voraus.
    </p>}
    {error && <p role="alert" className="wsInlineWarning">{error}</p>}
    {message && <p role="status">{message}</p>}
    {candidate && <>
      <p role="status">{states[candidate.state]}</p>
      <dl className="wsFacts">
        <div><dt>Steuerjahr</dt><dd>{candidate.year}</dd></div>
        <div><dt>Zuflusszeitpunkt</dt><dd>{timestamp(candidate.event_time_utc)}</dd></div>
        <div><dt>Menge</dt><dd><ExactQuantity value={candidate.quantity} /> {candidate.asset}</dd></div>
        <div><dt>Belegter Bruttozufluss</dt><dd>{money(candidate.gross_eur)}</dd></div>
      </dl>
      <details>
        <summary>Originalzeile und Prüfsummen</summary>
        <dl className="wsFacts">
          <div><dt>Importdatei</dt><dd>{String(raw?.filename || "Nicht hinterlegt")}</dd></div>
          <div><dt>Originalzeile</dt><dd>{String(raw?.row_number ?? "Nicht hinterlegt")}</dd></div>
          <div><dt>Original-SHA-256</dt><dd><code>{candidate.raw_sha256}</code></dd></div>
          <div><dt>Eingabebindung</dt><dd><code>{candidate.input_sha256}</code></dd></div>
        </dl>
        {payload !== null && <pre>{payload}</pre>}
      </details>
      {!current?.originalMatches ? <div>
        <p role="alert" className="wsInlineWarning">Die angezeigte Originalzeile passt nicht zur Eingabebindung.</p>
        <button type="button" onClick={() => { setAcknowledged(undefined); reloadDetail(); review.reload(); }}>
          Originalzeile erneut laden
        </button>
      </div> : <form className="wsForm" onSubmit={(submitEvent) => { submitEvent.preventDefault(); void submit(); }}>
        <p>Der bestätigte Betrag erscheint als Bruttozufluss nach § 22 Nr. 3 EStG in der Jahresauswertung. Werbungskosten, weitere Leistungen und die gemeinsame Jahresfreigrenze werden separat geprüft.</p>
        <label>Begründung
          <textarea rows={3} minLength={12} maxLength={1000} value={rationale} disabled={busy}
            onChange={(change) => setRationale(change.target.value)} />
        </label>
        <label><input type="checkbox" checked={acknowledged === acknowledgementKey} disabled={busy}
          onChange={(change) => setAcknowledged(change.target.checked ? acknowledgementKey : undefined)} />{" "}
          {revoke ? "Ich bestätige den Widerruf." : "Ich habe Originalzeile, privaten passiven Staking-Zufluss und den EUR-Wert bei Zugang geprüft."}
        </label>
        <div className="wsActionFooter">
          <button type="submit" disabled={!maySubmit}>
            {busy ? "Entscheidung wird gespeichert" : revoke ? "Bestätigung zurückziehen" : "Staking-Zufluss bestätigen"}
          </button>
        </div>
      </form>}
    </>}
  </section>;
}
