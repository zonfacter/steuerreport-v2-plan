import { useEffect, useRef, useState } from "react";
import { sha256Bytes } from "../sha256";
import { ApiReadError, readApi } from "./resource";
import { ExactQuantity } from "./Ui";

const cache = "/api/v1/prices/import/v1-fx-cache";
type Target = { asset: string; price_date: string; native_network?: string };
type Binding = { version: 1; sqlite_snapshot_sha256: string; requirements_sha256: string; provider_mapping_sha256: string };
type Candidate = { binding: Binding | null; source_issue: string | null };
type Match = {
  status: string; import_allowed: boolean; binding: Binding; asset: string; price_eur: string;
  asset_original: { provider_id: string; original_sha256: string; price_usd: string; price_date: string; period: string };
  fx_original: { original_sha256: string; usd_eur: string; reference_date: string; period: string };
};
type Verified = { match: Match; request: Record<string, unknown> };

const hints: Record<string, string> = {
  v1_db_missing: "Die V1-Preisdatenbank fehlt. Bitte den Importordner (reference/legacy-prices.db) oder den Serverpfad STEUERREPORT_V1_FX_DB_FILE prüfen.",
  v1_db_snapshot_unavailable: "Die V1-Preisdatenbank ließ sich nicht konsistent lesen. Bitte Quelle und Speicherplatz prüfen.",
  v1_fx_cache_evidence_basis_changed: "Der Cache oder Preisbedarf hat sich geändert. Bitte nochmals prüfen.",
  v1_fx_cache_evidence_candidate_missing: "Für diesen Tag gibt es keinen eindeutigen offenen V1-Kandidaten. Bitte Ticker, Kurstag und FX-Quelltag prüfen.",
  v1_fx_cache_evidence_provider_unsupported: "Die Quelle im V1-Cache passt nicht zu Yahoo und Frankfurter.",
  v1_fx_cache_evidence_fx_pair_unsupported: "Der Cache muss den EUR-Wert für einen USD enthalten.",
  v1_fx_cache_asset_original_period_incomplete: "Der UTC-Handelstag ist noch nicht abgeschlossen.",
  v1_fx_cache_asset_original_invalid: "Bitte die unveränderte Yahoo-JSON-Datei auswählen.",
  v1_fx_cache_asset_original_unmatched: "Yahoo-Ticker, Währung oder Tagesperiode passen nicht zum Kandidaten.",
  v1_fx_cache_asset_original_value_changed: "Der USD-Schlusskurs weicht vom V1-Cache ab.",
  v1_fx_cache_fx_original_invalid: "Bitte die unveränderte Frankfurter-JSON-Datei auswählen.",
  v1_fx_cache_fx_original_unmatched: "Im Frankfurter-Beleg fehlt eine passende USD/EUR-Tagesreferenz.",
  v1_fx_cache_fx_original_value_changed: "Wechselkurs oder FX-Quelltag weichen vom V1-Cache ab.",
};

async function readFile(file: File) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  const sha = Array.from(await sha256Bytes(bytes), (v) => v.toString(16).padStart(2, "0")).join("");
  return { sha, base64: btoa(binary) };
}

function sameBinding(a: Binding, b: Binding) {
  return a.version === 1 && b.version === 1 &&
    a.sqlite_snapshot_sha256 === b.sqlite_snapshot_sha256 &&
    a.requirements_sha256 === b.requirements_sha256 &&
    a.provider_mapping_sha256 === b.provider_mapping_sha256;
}

export function V1HistoricalPriceEvidence({ target, busy, onSubmit, onClose }: {
  target: Target; busy: boolean;
  onSubmit: (body: Record<string, unknown>) => Promise<void>; onClose: () => void;
}) {
  const [assetFile, setAssetFile] = useState<File>(), [fxFile, setFxFile] = useState<File>();
  const [verified, setVerified] = useState<Verified>();
  const [error, setError] = useState(""), [checking, setChecking] = useState(false);
  const controller = useRef<AbortController>();
  useEffect(() => () => controller.current?.abort(), []);
  function reset() { setError(""); setVerified(undefined); }

  async function check() {
    if (!assetFile || !fxFile || busy || checking) return;
    reset();
    if ([assetFile, fxFile].some((file) => !file.size || file.size > 2 * 1024 * 1024)) {
      setError("Beide Originaldateien müssen Daten enthalten und dürfen je höchstens 2 MiB groß sein.");
      return;
    }
    const current = new AbortController();
    controller.current = current;
    setChecking(true);
    try {
      const candidate = await readApi<Candidate>(cache + "/preview", current.signal, {});
      if (!candidate.binding || candidate.source_issue) {
        setError(hints[candidate.source_issue || ""] || "Kein prüfbarer Cache-Stand verfügbar.");
        return;
      }
      const [asset, fx] = await Promise.all([readFile(assetFile), readFile(fxFile)]);
      if (current.signal.aborted) return;
      const request = {
        binding: candidate.binding, asset: target.asset, price_date: target.price_date,
        asset_original_base64: asset.base64, fx_original_base64: fx.base64,
      };
      const match = await readApi<Match>(cache + "/evidence-preview", current.signal, request);
      if (current.signal.aborted) return;
      if (match.status !== "original_values_match" || match.import_allowed !== false ||
          !sameBinding(candidate.binding, match.binding) || match.asset !== target.asset ||
          match.asset_original.provider_id !== target.asset + "-USD" || match.asset_original.price_date !== target.price_date ||
          match.asset_original.period !== "utc_day_close" || match.fx_original.period !== "fx_daily_reference" ||
          match.asset_original.original_sha256 !== asset.sha || match.fx_original.original_sha256 !== fx.sha) {
        setError("Die Antwort gehört nicht eindeutig zu den ausgewählten Originalen. Bitte erneut prüfen.");
        return;
      }
      setVerified({ match, request: { ...request, expected_asset_sha256: asset.sha, expected_fx_sha256: fx.sha } });
    } catch (reason) {
      if (!current.signal.aborted) setError((reason instanceof ApiReadError && hints[reason.code || ""]) ||
        "Die Originaldateien konnten nicht geprüft werden. Der Kurs bleibt offen.");
    } finally { if (!current.signal.aborted) setChecking(false); }
  }

  return <section className="wsManualPrice" aria-label="V1-Kursbelege prüfen">
    <h3>V1-Kursbelege für {target.asset} am {target.price_date} UTC</h3>
    <p>Netzwerk {target.native_network}. Die Anwendung vergleicht beide JSON-Dateien mit der eingerichteten V1-Preisdatenbank. Es gibt keinen externen Abruf.</p>
    <fieldset disabled={busy || checking}>
      <legend>Originaldateien bis je 2 MiB</legend>
      <label>Yahoo-Tageskurs in USD<input type="file" accept=".json,application/json"
        onChange={(e) => { reset(); setAssetFile(e.target.files?.[0]); }} /></label>
      <label>Frankfurter-Wechselkurs USD/EUR<input type="file" accept=".json,application/json"
        onChange={(e) => { reset(); setFxFile(e.target.files?.[0]); }} /></label>
      <button type="button" disabled={!assetFile || !fxFile} onClick={() => void check()}>Originale mit V1 abgleichen</button>
    </fieldset>
    {checking && <p role="status">Die Anwendung prüft den Cache und die Originaldateien.</p>}
    {error && <p role="alert" className="wsWarning">{error}</p>}
    {verified && <>
      <p role="status">Die Kurswerte stimmen überein. Der UTC-Tagesabschluss und die FX-Referenz belegen keine genaue Uhrzeit.</p>
      <p>{verified.match.asset_original.provider_id} · <ExactQuantity value={verified.match.asset_original.price_usd} /> USD ·
        FX-Quelltag {verified.match.fx_original.reference_date} · <ExactQuantity value={verified.match.fx_original.usd_eur} /> EUR je USD</p>
      <p><strong><ExactQuantity value={verified.match.price_eur} /> EUR je {target.asset}</strong></p>
      <details className="wsTechnical"><summary>SHA-256 der Originaldateien</summary>
        <p>Yahoo <code>{verified.match.asset_original.original_sha256}</code></p>
        <p>Frankfurter <code>{verified.match.fx_original.original_sha256}</code></p>
      </details>
      <p>Die Vorschau prüft die Buchungen und speichert die Originale privat. Die Übernahme erfordert eine eigene Bestätigung.</p>
      <button type="button" className="wsPrimary" disabled={busy || checking}
        onClick={() => void onSubmit(verified.request)}>Isolierte V1-Kursvorschau erstellen</button>
    </>}
    <button type="button" disabled={busy} onClick={onClose}>Schließen</button>
  </section>;
}
