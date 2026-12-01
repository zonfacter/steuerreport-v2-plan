/* Lokale, synthetische Komponentenfixture. Keine Finanzdaten oder Anbieter. */
const http = require('node:http');
const { createHash } = require('node:crypto');
const { createRequire } = require('node:module');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const frontend = path.join(root, 'frontend');
const { buildSync } = createRequire(path.join(frontend, 'package.json'))('esbuild');
const markdown = '# Synthetischer partieller Audit\nKeine Jahresfreigabe.\n';
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
const reportId = (year) => `tax-filing-audit-${year}-${'a'.repeat(24)}`;
function report(year, scenario) {
  return {
    schema_version: 'tax-filing-audit-v3', year,
    report_id: reportId(year), generated_at_utc: '2026-11-29T09:00:00Z',
    detail_comparison_status: scenario === 'missing' ? 'not_available' : 'partial',
    status: 'review_required', report_content_sha256: 'a'.repeat(64),
    markdown_content_sha256: sha(markdown),
    reference: scenario === 'missing' ? null : { snapshot_id: 'synthetische-referenz', integrity_status: 'verified' },
    tax_line_count_reference: scenario === 'missing' ? null : 21, tax_line_count_current: 21,
    reconciliation: [{ key: 'synthetic', label: 'Synthetische Gewinnsumme',
      reference_value_eur: null, current_value_eur: '1.000000000000000001',
      aggregate_delta_eur: null, individual_delta_eur: null, residual_eur: null,
      status: 'not_available' }],
    deltas: Array.from({ length: 21 }, (_, index) => ({
      position_kind: 'tax_line', change_kind: 'changed',
      stable_event_id_or_fingerprint: `synthetisches-ereignis-${index + 1}`,
      asset: 'TEST', source: 'synthetisch', old_value_eur: '0',
      new_value_eur: '0.000000000000000001', value_delta_eur: '0.000000000000000001',
      quantity_old: '1', quantity_new: '1', fifo_lot_old: null, fifo_lot_new: null,
      cause: 'unknown', cause_explanation: 'Die Ursache ist nicht belegt.', review_required: true,
    })),
    open_review_points: ['Kein Nachweis einer realen Migration.'],
  };
}
const harness = `import React, {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {TaxFilingAuditPanel} from './src/workspace/TaxFilingAuditPanel';
function Fixture(){const [year,setYear]=useState('2025');return <>
<p>Synthetische Komponentenfixture, keine Produktivdaten.</p>
<button onClick={()=>setYear(y=>y==='2025'?'2024':'2025')}>Testjahr wechseln</button>
<button onClick={()=>window.dispatchEvent(new Event('steuerreport:refresh'))}>Prüfstand als veraltet markieren</button>
<TaxFilingAuditPanel year={year}/></>};
createRoot(document.getElementById('fixture')).render(<Fixture/>);`;
const bundle = buildSync({
  stdin: { contents: harness, resolveDir: frontend, loader: 'tsx' },
  bundle: true, write: false, format: 'iife', jsx: 'automatic',
  define: { 'import.meta.env.VITE_API_BASE': '""' },
}).outputFiles[0].text;
const styles = fs.readFileSync(path.join(frontend, 'src/workspace/workspace.css'), 'utf8');
const scenarios = ['partial', 'missing', 'stale', 'tampered-json', 'tampered-md', 'wrong-header', 'oversized', 'wrong-year', 'error', 'slow'];
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (req.method !== 'GET') { res.writeHead(405).end(); return; }
  if (url.pathname === '/') {
    const selected = url.searchParams.get('scenario') || 'partial';
    if (!scenarios.includes(selected)) { res.writeHead(400).end(); return; }
    res.setHeader('Set-Cookie', `audit_fixture=${selected}; SameSite=Strict; Path=/`);
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    res.end(`<!doctype html><html lang="de"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Synthetische Auditprüfung</title><style>body{font:16px system-ui;padding:16px;max-width:1200px;margin:auto}button,a{margin:4px}td,th{text-align:left;vertical-align:top;padding:8px}${styles}</style><h1>Synthetische Auditprüfung</h1><nav>${scenarios.map(s => `<a href="/?scenario=${s}">${s}</a>`).join(' ')}</nav><main id="fixture"></main><script>${bundle}</script></html>`);
    return;
  }
  const match = /^\/api\/v1\/tax-years\/(\d{4})\/filing-audit-report(\.json|\.md)?$/.exec(url.pathname);
  if (!match) { res.writeHead(404).end(); return; }
  const scenario = /audit_fixture=([a-z-]+)/.exec(req.headers.cookie || '')?.[1] || 'partial';
  const year = Number(match[1]);
  const payload = report(scenario === 'wrong-year' ? 2024 : year, scenario);
  const json = JSON.stringify(payload, null, 2) + '\n';
  res.setHeader('Cache-Control', 'no-store');
  res.setHeader('X-Steuerreport-Audit-Report-ID', payload.report_id);
  res.setHeader('X-Steuerreport-Audit-JSON-SHA256', sha(json));
  const error = (code) => {
    res.writeHead(409, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ detail: { code, message: code } }));
  };
  if (!match[2]) {
    if (scenario === 'error') { error('synthetic_failure'); return; }
    const send = () => {
      if (res.destroyed) return;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', data: payload, errors: [], warnings: [] }));
    };
    if (scenario === 'slow') setTimeout(send, 1500); else send();
    return;
  }
  if (scenario === 'stale' || url.searchParams.get('expected_report_id') !== payload.report_id) {
    error('filing_audit_report_changed'); return;
  }
  if (scenario === 'wrong-header') res.setHeader('X-Steuerreport-Audit-Report-ID', reportId(2024));
  if (scenario === 'oversized') {
    res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': 64 * 1024 * 1024 + 1 });
    res.end('{}'); return;
  }
  let body = match[2] === '.json' ? json : markdown;
  if (scenario === 'tampered-json' && match[2] === '.json') body = json.replace('1.000000000000000001', '9.000000000000000001');
  if (scenario === 'tampered-md' && match[2] === '.md') body += 'Geaenderter Inhalt.\n';
  res.writeHead(200, { 'Content-Type': match[2] === '.json' ? 'application/json' : 'text/markdown; charset=utf-8' });
  res.end(body);
});
server.listen(Number(process.env.FILING_AUDIT_FIXTURE_PORT || 18765), '127.0.0.1', () => {
  process.stdout.write(`Fixture bereit: http://127.0.0.1:${server.address().port}/\n`);
});
