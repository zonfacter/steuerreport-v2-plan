// Reproduzierbare Gegenproben am echten UI-Modul; kein Browser, Backend oder Netzwerk.
// Voraussetzung: Node 22+ und die mit npm ci installierten Frontendabhaengigkeiten.
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const { createRequire } = require("node:module");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const frontend = path.join(root, "frontend");
const frontendRequire = createRequire(path.join(frontend, "package.json"));
const source = "frontend/src/workspace/TaxFilingAuditPanel.tsx";
const { buildSync } = frontendRequire("esbuild");
const bundle = buildSync({
  absWorkingDir: frontend,
  entryPoints: ["src/workspace/TaxFilingAuditPanel.tsx"],
  bundle: true, write: false, platform: "node", format: "cjs", jsx: "automatic",
  define: { "import.meta.env.VITE_API_BASE": '""' },
}).outputFiles[0].text;
const loaded = { exports: {} };
// Das UI-Modul liest beim Import nur den Origin; React wird nicht gemountet.
new Function("module", "exports", "require", "window", bundle)(
  loaded, loaded.exports, frontendRequire,
  { location: { origin: "http://synthetic.invalid" } },
);
const { auditReconciliationLabel, parseFilingAuditReport: parse, readBoundedAuditBytes: read } = loaded.exports;
const hash = "a".repeat(64);

function fixture() {
  return {
    schema_version: "tax-filing-audit-v3", year: 2025,
    report_id: `tax-filing-audit-2025-${hash.slice(0, 24)}`,
    generated_at_utc: "2026-11-29T10:00:00Z",
    detail_comparison_status: "partial", status: "reconciled",
    report_content_sha256: hash, markdown_content_sha256: "b".repeat(64),
    reference: null, tax_line_count_reference: null, tax_line_count_current: 1,
    reconciliation: [{
      key: "synthetic", label: "Synthetisches exaktes Delta",
      reference_value_eur: null, current_value_eur: "1.000000000000000001",
      aggregate_delta_eur: null, individual_delta_eur: "0.000000000000000001",
      residual_eur: null, status: "not_available",
    }],
    deltas: [{
      position_kind: "tax_line", change_kind: "added",
      stable_event_id_or_fingerprint: "synthetic:event", asset: "TEST", source: "synthetic",
      old_value_eur: null, new_value_eur: "1.000000000000000001", value_delta_eur: null,
      quantity_old: null, quantity_new: "1", fifo_lot_old: null, fifo_lot_new: "synthetic:lot",
      cause: "unknown", cause_explanation: "Kein synthetischer Referenzbeleg.",
      review_required: true,
    }],
    open_review_points: ["Synthetische Referenz fehlt."],
  };
}

async function main() {
  const passed = [];
  const test = async (name, check) => { await check(); passed.push(name); };

  await test("Decimalpraezision und unbekannte Referenz bleiben erhalten", () => {
    const report = parse(fixture(), "2025");
    assert.equal(report.reconciliation[0].current_value_eur, "1.000000000000000001");
    assert.equal(report.tax_line_count_reference, null);
    assert.equal(report.deltas[0].old_value_eur, null);
  });

  const invalid = [
    ["Falsches Antwortjahr", (report) => { report.year = 2024; }],
    ["Nicht an Inhalt gebundene Bericht-ID", (report) => { report.report_id = `tax-filing-audit-2025-${"c".repeat(24)}`; }],
    ["Nicht unterstuetztes Schema", (report) => { report.schema_version = "tax-filing-audit-v2"; }],
    ["Unbelegte vollstaendige Detailabdeckung", (report) => { report.detail_comparison_status = "complete"; }],
    ["Unbekannter Freigabestatus", (report) => { report.status = "approved"; }],
    ["Ungueltiger Markdownhash", (report) => { report.markdown_content_sha256 = "bad"; }],
    ["Monetaere Gleitkommazahl", (report) => { report.reconciliation[0].current_value_eur = 1.1; }],
    ["Nicht endlicher Geldwert", (report) => { report.deltas[0].new_value_eur = "NaN"; }],
    ["Negative Referenzanzahl", (report) => { report.tax_line_count_reference = -1; }],
    ["Unsichere ganzzahlige Anzahl", (report) => { report.tax_line_count_current = Number.MAX_SAFE_INTEGER + 1; }],
    ["Text statt Review-Boolean", (report) => { report.deltas[0].review_required = "false"; }],
    ["Zu viele Positionszeilen", (report) => { report.deltas = Array(100001).fill({}); }],
    ["Unbekannter Ueberleitungsstatus", (report) => { report.reconciliation[0].status = "approved"; }],
    ["Nicht lesbarer Pruefpunkt", (report) => { report.open_review_points = [null]; }],
  ];
  for (const [name, mutate] of invalid) {
    await test(name, () => {
      const report = fixture();
      mutate(report);
      assert.throws(() => parse(report, "2025"));
    });
  }

  await test("Server-URL wird nicht als Downloadziel uebernommen", () => {
    const report = fixture();
    report.json_artifact_endpoint = "https://untrusted.invalid/steal";
    assert.equal(Object.hasOwn(parse(report, "2025"), "json_artifact_endpoint"), false);
  });
  await test("Echte Null bleibt von unbekannt unterscheidbar", () => {
    const report = fixture();
    report.reconciliation[0].reference_value_eur = "0";
    assert.equal(parse(report, "2025").reconciliation[0].reference_value_eur, "0");
  });

  await test("Gleiche Summen belegen keine Einzelüberleitung", () => {
    const report = fixture();
    const row = report.reconciliation[0];
    row.reference_value_eur = row.current_value_eur;
    row.aggregate_delta_eur = "0";
    row.individual_delta_eur = null;
    const parsedRow = parse(report, "2025").reconciliation[0];
    assert.equal(parsedRow.aggregate_delta_eur, "0");
    assert.equal(parsedRow.individual_delta_eur, null);
    assert.equal(parsedRow.residual_eur, null);
    assert.equal(auditReconciliationLabel(parsedRow), "Einzelpositionsnachweis fehlt");
    assert.equal(auditReconciliationLabel(parse(fixture(), "2025").reconciliation[0]), "Referenzsumme fehlt");
  });

  const signal = new AbortController().signal;
  await test("Stream genau auf Groessengrenze", async () => {
    assert.equal(new TextDecoder().decode(await read(new Response("12345678"), signal, 8)), "12345678");
  });
  await test("Zu grosse angekuendigte Antwort wird abgewiesen", async () => {
    await assert.rejects(read(new Response("12345678", { headers: { "Content-Length": "8" } }), signal, 7));
  });
  await test("Zu grosser Stream ohne Header wird abgebrochen", async () => {
    let cancelled = false;
    const stream = new ReadableStream({
      start(controller) { controller.enqueue(new TextEncoder().encode("12345678")); },
      cancel() { cancelled = true; },
    });
    await assert.rejects(read(new Response(stream), signal, 7));
    assert.equal(cancelled, true);
  });
  await test("Fehlender Antwortstream", async () => {
    await assert.rejects(read(new Response(null), signal, 8));
  });
  await test("Vorab abgebrochener Leseauftrag", async () => {
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(read(new Response("123"), controller.signal, 8));
  });
  await test("Ungueltige Groessenangabe", async () => {
    await assert.rejects(read(new Response("123", { headers: { "Content-Length": "bad" } }), signal, 8));
  });

  assert.equal(passed.length, 24, "Alle festgelegten Gegenproben muessen ausgefuehrt werden.");
  console.log(JSON.stringify({
    passed: passed.length,
    synthetic: true,
    scope: "UI-Parser und begrenzter Streamreader; kein Browser-, Backend- oder Steuerabnahmenachweis",
    source,
    source_sha256: createHash("sha256").update(fs.readFileSync(path.join(root, source))).digest("hex"),
    cases: passed,
  }, null, 2));
}

main().catch((error) => {
  console.error("Audit-Panel-Gegenprobe fehlgeschlagen.");
  console.error(error);
  process.exitCode = 1;
});
