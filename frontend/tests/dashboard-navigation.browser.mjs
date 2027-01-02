import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer } from "vite";
import react from "@vitejs/plugin-react";

test("ledger history keeps its year and portfolio coverage stays separate from price freshness", async () => {
  if (!process.env.PLAYWRIGHT_CORE || !process.env.CHROMIUM_EXECUTABLE) {
    throw new Error("Set PLAYWRIGHT_CORE and CHROMIUM_EXECUTABLE to local installations");
  }
  const { chromium } = await import(process.env.PLAYWRIGHT_CORE);
  const cacheDir = mkdtempSync(join(tmpdir(), "steuerreport-vite-test-"));
  const server = await createServer({
    configFile: false, envFile: false, root: process.cwd(), plugins: [react()],
    cacheDir,
    define: { "import.meta.env.VITE_API_BASE": JSON.stringify("http://fixture.invalid") },
    server: { host: "127.0.0.1", port: 0 }
  });
  let browser;
  try {
    await server.listen();
    const address = server.httpServer.address();
    const origin = `http://127.0.0.1:${address.port}`;
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE, headless: true, args: ["--no-sandbox"] });
    const page = await browser.newPage();
    const requests = [];
    const blocked = [];
    let portfolioMode = "empty";
    let failRisk = false;
    let quoteGate;
    let observedPrice = "6.125";
    await page.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin === origin && !url.pathname.startsWith("/api/")) return route.continue();
      if (url.origin !== "http://fixture.invalid" || !url.pathname.startsWith("/api/") || request.method() !== "GET") {
        blocked.push(`${request.method()} ${url.origin}${url.pathname}`);
        return route.abort();
      }
      requests.push(url);
      if (failRisk && url.pathname === "/api/v1/portfolio/token-risk") {
        failRisk = false;
        return route.fulfill({ status: 503, headers: { "Access-Control-Allow-Origin": "*" }, body: "{}" });
      }
      let data = {};
      if (url.pathname === "/api/v1/workspace/status") data = {
        dashboard_sources: url.searchParams.get("include_dashboard_sources") === "true" ? [] : undefined,
        available_years: [2018, 2024, 2025, 2026, 2027, 2034],
        year: Number(url.searchParams.get("year")), balance_entries: 1, events_count: 1, owned_sources_count: 1,
        dimensions: {}, next_section: "sources", next_action: "Prüfen", summary: "Test", final_available: false
      };
      if (url.pathname === "/api/v1/portfolio/snapshot") {
        const row = (asset, value_eur, price_status, offsetDays) => ({
          asset, quantity: "1", value_eur, price_status, price_sources: offsetDays === null ? [] : ["synthetic"],
          priced_at_latest: offsetDays === null ? null : new Date(Date.now() + offsetDays * 86400000).toISOString(),
        });
        const assets = portfolioMode === "empty" ? [] : [
          row("RECENT", "20", "fresh", portfolioMode === "future" ? 1 : -1),
          row("OLDER", "10", "stale", -5), row("MISSING", "0", "missing", null),
          row("REJECTED", "0", "missing", null),
        ];
        data = { total_value_eur: assets.length ? "30" : "0",
          positions: assets.map((row) => ({ ...row, balance_source: row.asset === "RECENT" ? "solana_wallet" : "ledger" })),
          unpriced_live_assets: assets.length ? { solana_wallet: ["UNVERIFIED"] } : {},
          asset_summary: assets, account_summary: [], excluded_account_summary: [],
          valuation_coverage_status: assets.length ? "partial" : "empty", missing_price_assets: assets.length ? ["MISSING", "REJECTED"] : [],
          price_selection_diagnostics: assets.length ? [{ asset: "REJECTED", candidate_count: 1, future_count: 1 }] : [],
        };
      }
      if (url.pathname === "/api/v1/prices/market-observations") {
        if (quoteGate) await quoteGate;
        const observation = (asset, price_eur, ageDays) => ({
          asset, price_eur, observed_at: new Date(Date.now() - ageDays * 86400000).toISOString(),
          fetched_at: new Date().toISOString(), source: "synthetic", provider_id: "test:" + asset,
        });
        data = { observations: [observation("RECENT", observedPrice, 1), observation("OLDER", "2.75", 5)] };
      }
      if (url.pathname === "/api/v1/prices/coverage") data = { missing_count: 0, missing_assets: [], missing: [] };
      if (url.pathname === "/api/v1/workspace/sources") data = { sources: [] };
      if (url.pathname === "/api/v1/cockpit/summary") data = { portfolio_performance: { live_value_eur: null }, live_reconciliation: {} };
      if (url.pathname === "/api/v1/portfolio/value-history") {
        const to = url.searchParams.get("to_date");
        const day = to || new Date().toISOString().slice(0, 10);
        data = { points: [
          { date: day, as_of: to ? `${to}T23:59:59.999999Z` : new Date(Date.now() - 5000).toISOString(), total_value_eur: "10", positions_count: 1, missing_price_assets: [] },
          { date: day, as_of: new Date(Date.now() + 3600000).toISOString(), total_value_eur: "999", positions_count: 1, missing_price_assets: [] }
        ], methodology: "synthetic" };
      }
      return route.fulfill({ status: 200, contentType: "application/json", headers: { "Access-Control-Allow-Origin": "*" }, body: JSON.stringify({ status: "ok", data }) });
    });
    const current = new Date().getUTCFullYear();
    const past = String(current - 1);
    const older = String(current - 2);
    await page.goto(`${origin}/#dashboard?tab=development&year=2024`);
    const historyYear = page.getByLabel("Kalenderjahr der Ledger-Historie");
    await historyYear.waitFor();
    await page.waitForFunction((year) => new URLSearchParams(location.hash.split("?")[1]).get("history_year") === year, String(current));
    await page.getByText("Stichtag:", { exact: false }).waitFor();
    assert.equal(await page.getByLabel("Gemeinsames Steuerjahr").inputValue(), "2024");
    const taxYear = page.getByLabel("Gemeinsames Steuerjahr");
    await taxYear.getByRole("option", { name: "2034" }).waitFor({ state: "attached" });
    assert.equal(await taxYear.getByRole("option", { name: "2018" }).count(), 1);
    assert.equal(await taxYear.getByRole("option", { name: "2027" }).count(), 1);
    assert.equal(await historyYear.inputValue(), String(current));
    assert.ok(requests.some((url) => url.pathname.endsWith("/value-history") && url.searchParams.get("from_date") === `${current}-01-01` && !url.searchParams.has("to_date")));
    assert.equal(await page.getByText("999,00 EUR", { exact: false }).count(), 0);

    await historyYear.selectOption(past);
    await page.waitForFunction((year) => new URLSearchParams(location.hash.split("?")[1]).get("history_year") === year, past);
    await page.waitForFunction((date) => document.querySelector('[aria-label="Historische Ledgerwerte"]')?.textContent.includes(date), `${past}-12-31`);
    assert.ok(requests.some((url) => url.pathname.endsWith("/value-history") && url.searchParams.get("to_date") === `${past}-12-31`));
    await historyYear.selectOption(older);
    await page.waitForFunction((year) => new URLSearchParams(location.hash.split("?")[1]).get("history_year") === year, older);
    await page.waitForFunction((date) => document.querySelector('[aria-label="Historische Ledgerwerte"]')?.textContent.includes(date), `${older}-12-31`);
    await page.goBack();
    await page.waitForFunction((year) => document.querySelector('[aria-label="Kalenderjahr der Ledger-Historie"]')?.value === year, past);
    await page.waitForFunction((date) => document.querySelector('[aria-label="Historische Ledgerwerte"]')?.textContent.includes(date), `${past}-12-31`);
    await page.goBack();
    await page.waitForFunction((year) => document.querySelector('[aria-label="Kalenderjahr der Ledger-Historie"]')?.value === year, String(current));
    await page.getByText("Stichtag:", { exact: false }).waitFor();
    await page.goForward();
    await page.waitForFunction((year) => document.querySelector('[aria-label="Kalenderjahr der Ledger-Historie"]')?.value === year, past);
    await page.waitForFunction((date) => document.querySelector('[aria-label="Historische Ledgerwerte"]')?.textContent.includes(date), `${past}-12-31`);
    await page.reload();
    await page.waitForFunction((year) => document.querySelector('[aria-label="Kalenderjahr der Ledger-Historie"]')?.value === year, past);
    await page.waitForFunction((date) => document.querySelector('[aria-label="Historische Ledgerwerte"]')?.textContent.includes(date), `${past}-12-31`);
    assert.equal(await page.getByLabel("Gemeinsames Steuerjahr").inputValue(), "2024");

    await page.goto(`${origin}/#dashboard?tab=development&year=2024&history_year=2099`);
    await page.waitForFunction((year) => new URLSearchParams(location.hash.split("?")[1]).get("history_year") === year, String(current));
    assert.equal(await page.getByLabel("Gemeinsames Steuerjahr").inputValue(), "2024");

    const rolling = page.getByLabel("Zeitraum der Ledger-Historie");
    await rolling.selectOption("30");
    await page.waitForFunction(() => location.hash.includes("history_days=30"));
    await page.getByText("Stichtag:", { exact: false }).waitFor();
    assert.equal(await historyYear.count(), 0);
    assert.equal(await page.getByLabel("Gemeinsames Steuerjahr").inputValue(), "2024");
    const start = new Date();
    start.setUTCDate(start.getUTCDate() - 29);
    assert.ok(requests.some((url) => url.pathname.endsWith("/value-history") &&
      url.searchParams.get("from_date") === start.toISOString().slice(0, 10) &&
      url.searchParams.get("interval") === "day" && !url.searchParams.has("to_date")));
    await page.reload();
    await page.waitForFunction(() => document.querySelector('[aria-label="Zeitraum der Ledger-Historie"]')?.value === "30");
    await page.getByText("Stichtag:", { exact: false }).waitFor();
    await rolling.selectOption("");
    await historyYear.waitFor();

    portfolioMode = "stored";
    let releaseQuotes;
    quoteGate = new Promise((resolve) => { releaseQuotes = resolve; });
    await page.goto("about:blank");
    const first = requests.length;
    const pending = page.waitForRequest((req) => new URL(req.url()).pathname === "/api/v1/prices/market-observations");
    await page.goto(`${origin}/#dashboard?tab=holdings&year=2024`);
    await pending;
    await page.getByRole("heading", { name: "30,00 EUR" }).waitFor();
    assert.ok(!requests.slice(first).some((url) => /workspace\/status|cockpit\/summary/.test(url.pathname)));
    await page.waitForRequest((req) => new URL(req.url()).pathname === "/api/v1/workspace/status", { timeout: 10000 });
    releaseQuotes();
    quoteGate = undefined;
    await page.waitForLoadState("networkidle");
    await page.goto(`${origin}/#dashboard?tab=holdings&year=2024`);
    await page.reload();
    const holding = (symbol) => page.getByRole("row").filter({ has: page.getByRole("button", { name: symbol, exact: true }) });
    await page.getByRole("heading", { name: "30,00 EUR" }).waitFor();
    await page.getByText("Fehlende Kurse: MISSING", { exact: true }).waitFor();
    await page.getByText("Keine verwendbare Preiszeile: REJECTED", { exact: true }).waitFor();
    await holding("REJECTED").getByText("Kurszeitpunkt liegt in der Zukunft", { exact: true }).waitFor();
    await holding("OLDER").getByText("Marktkurs veraltet", { exact: true }).waitFor();
    await holding("MISSING").getByText("Keine Marktbeobachtung gespeichert", { exact: true }).waitFor();
    await holding("RECENT").getByText("6,125", { exact: true }).waitFor();
    await holding("RECENT").getByText("Gespeicherter Live-Anker · solana_wallet").waitFor();
    await page.getByLabel("Ungeprüfte Wallet-Symbole").getByText(/UNVERIFIED/).waitFor();
    assert.equal(await holding("UNVERIFIED").count(), 0);
    const statusReads = requests.filter((url) => url.pathname === "/api/v1/workspace/status").length;
    observedPrice = "7.375";
    await page.evaluate(() => window.dispatchEvent(new Event("steuerreport:market-observations-refresh")));
    await holding("RECENT").getByText("7,375", { exact: true }).waitFor();
    assert.equal(requests.filter((url) => url.pathname === "/api/v1/workspace/status").length, statusReads);
    assert.equal(await page.getByRole("heading", { name: "30,00 EUR" }).count(), 1);
    const names = ["/portfolio/snapshot", "/portfolio/token-risk", "/portfolio/sources",
      "/tax/holding-periods", "/tax/loss-realization-planner", "/prices/coverage"];
    assert.equal(requests.filter(url => url.pathname === "/api/v1/workspace/sources").length, 0);
    assert.ok(requests.some(url => url.searchParams.get("include_dashboard_sources") === "true"));
    const portfolioStart = requests.length;
    const counts = () => names.map(name => requests.slice(portfolioStart).filter(url => url.pathname === "/api/v1" + name).length);
    failRisk = true;
    await page.goto(`${origin}/#portfolio?tab=overview&year=2024`);
    const savedValue = page.locator("section.portfolioDecision");
    await savedValue.getByRole("heading", { name: "30,00 EUR" }).waitFor();
    await savedValue.getByText("Bewertung ist unvollständig").waitFor();
    await savedValue.getByText(/Anbieterzeit ungeprüft/).waitFor();
    await savedValue.getByText(/Gespeicherter Kurs veraltet/).waitFor();
    await savedValue.getByText(/Kurs fehlt/).waitFor();
    assert.equal(await savedValue.getByText(/Preisstand|\b(?:100|0)(?:[,.]\d+)?\s*%/).count(), 0);

    const retry = page.getByRole("button", { name: "Token-Risiko erneut laden" });
    await retry.waitFor();
    assert.deepEqual(counts(), [1, 1, 1, 1, 1, 1]);
    await retry.click();
    await page.waitForLoadState("networkidle");
    await page.waitForFunction(() => !document.body.innerText.includes("Teilweise geladen. Fehlgeschlagen"));
    assert.deepEqual(counts(), [1, 2, 1, 1, 1, 1]);
    await page.goto(`${origin}/#portfolio?tab=prices&year=2024`);
    await page.locator(".wsPriceWorkspace").waitFor();
    await page.waitForLoadState("networkidle");
    assert.deepEqual(counts(), [1, 2, 1, 1, 1, 1]);
    await page.goto(`${origin}/#portfolio?tab=overview&year=2024`);
    await savedValue.waitFor();
    portfolioMode = "future";
    await page.reload();
    await savedValue.getByRole("heading", { name: "Bewertung zur Prüfung" }).waitFor();
    await savedValue.getByText(/Kurszeitpunkt liegt in der Zukunft/).waitFor();
    assert.equal(await savedValue.getByRole("heading", { name: "30,00 EUR" }).count(), 0);
    await page.goto(`${origin}/#dashboard?tab=holdings&year=2024`);
    await page.getByRole("heading", { name: "Bewertung zur Prüfung" }).waitFor();
    assert.equal(await page.getByRole("heading", { name: "30,00 EUR" }).count(), 0);
    await holding("RECENT").getByText("Nicht bewertet").waitFor();
    assert.deepEqual(blocked, []);
  } finally {
    if (browser) await browser.close();
    await server.close();
    rmSync(cacheDir, { recursive: true, force: true });
  }
});
