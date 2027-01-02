"""Browserabnahme mit echtem Preisrouter und disponiblen Daten; kein Live-Netz."""
import argparse
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import csv
import io
import hashlib
import os
from pathlib import Path
import re
import tempfile
import zipfile
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import UUID


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--browser-executable")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="historical-prices-browser-") as temporary, ExitStack() as stack:
        state = Path(temporary)
        stack.enter_context(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith("STEUERREPORT_"):
                del os.environ[key]
        (state / "imports").mkdir()
        os.environ.update(STEUERREPORT_STATE_DIR=str(state), STEUERREPORT_PRIVATE_PROFILE=str(state / "profile.json"),
                          STEUERREPORT_USERTRANSFER_ROOT=str(state / "imports"),
                          STEUERREPORT_V1_FX_DB_FILE=str(state / "imports" / "synthetic-v1.sqlite"),
                          STEUERREPORT_PRIVATE_CONFIG_DIR=str(state / "configs"), STEUERREPORT_V2_DB=str(state / "test.duckdb"))
        (state / "profile.json").write_text("{}\n")
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import httpx
        from playwright.sync_api import expect, sync_playwright
        from steuerreport_v2.api.historical_prices import build_historical_prices_router
        from steuerreport_v2.contracts.events import CanonicalEventCreate
        from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
        from steuerreport_v2.contracts.request_limits import RequestLimitProfile, RequestLimitsConfig
        from steuerreport_v2.db.duckdb_store import DuckDbStore
        from steuerreport_v2.domain import historical_prices as module
        from steuerreport_v2.domain.external_http import managed_client
        from steuerreport_v2.domain.historical_prices import HistoricalPriceService
        from steuerreport_v2.domain.request_limits import RequestLimiter
        from ux_workspace_fixtures import WorkspaceFixture
        store = DuckDbStore(state / "test.duckdb")
        for index in range(26):
            store.add_canonical_event(CanonicalEventCreate(source="solana_rpc", source_ref=f"synthetic-sol-{index}",
                event_time=datetime(2024, 1, 2, 12, tzinfo=timezone.utc) + timedelta(days=index), event_type="transfer", asset="SOL", quantity=Decimal("2")))
        batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc", filename="synthetic-mint.json"))
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps({"mint": "Ab" + "1" * 30})))
        store.add_canonical_event(CanonicalEventCreate(source="solana_rpc", source_ref="synthetic-token",
            raw_object_id=raw.raw_object_id, event_time=datetime(2025, 1, 5, 12, tzinfo=timezone.utc),
            event_type="transfer", asset="SYNTHETIC_TOKEN", quantity=Decimal("2")))
        store.add_canonical_event(CanonicalEventCreate(source="solana_rpc", source_ref="synthetic-unknown",
            event_time=datetime(2025, 1, 5, 12, tzinfo=timezone.utc), event_type="transfer", asset="SYNTHETIC_UNKNOWN", quantity=Decimal("2")))
        store.add_canonical_event(CanonicalEventCreate(source="manual", source_ref="synthetic-eur",
            event_time=datetime(2023, 6, 2, 12, tzinfo=timezone.utc), event_type="transfer", asset="EUR", quantity=Decimal("100")))
        limiter = RequestLimiter(state_root=state)
        limiter.write_config(RequestLimitsConfig(default_profile=RequestLimitProfile(requests_per_second=100, requests_per_minute=6000, burst=100)), expected_revision=0)
        provider_calls = []
        automatic_fallback = [False]
        def provider(request):
            call = {"host": request.url.host, "path": request.url.path}
            provider_calls.append(call)
            if request.url.host == "api.frankfurter.dev":
                first, last = date.fromisoformat(request.url.params["from"]), date.fromisoformat(request.url.params["to"])
                return httpx.Response(200, json=[{"base": "USD", "quote": "EUR", "date": (first + timedelta(days=offset)).isoformat(), "rate": "0.92"}
                    for offset in range((last - first).days + 1) if (first + timedelta(days=offset)).weekday() < 5])
            assert request.url.host == "coins.llama.fi", "Unerwarteter Mock-Provider"
            assert request.url.path == "/batchHistorical"
            coins = json.loads(request.url.params["coins"])
            call["coins"] = coins
            if automatic_fallback[0]:
                # WSOL bleibt auch bei der nahen Suche leer; nur die belegte native Referenz liefert Preise.
                coins = {identifier: timestamps for identifier, timestamps in coins.items() if identifier == "coingecko:solana"}
            return httpx.Response(200, json={"coins": {identifier: {"prices": [{"timestamp": timestamp, "price": "150", "confidence": "0.99"} for timestamp in timestamps]} for identifier, timestamps in coins.items()}})
        stack.enter_context(patch.object(module, "managed_client", lambda **kw: managed_client(transport=httpx.MockTransport(provider), limiter=limiter, **kw)))
        app = FastAPI()
        app.include_router(build_historical_prices_router(store, lambda: None))
        client = stack.enter_context(TestClient(app))
        fixture = WorkspaceFixture()
        fixture.fresh = True
        service = HistoricalPriceService(store)
        def source_snapshot():
            return {"raw": [row.model_dump(mode="json") for row in store.list_raw_objects(limit=None)],
                    "canonical": [row.model_dump(mode="json") for row in store.list_canonical_events()]}
        original_sources = source_snapshot()
        before = service._revision()
        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                # Chromium-Downloads koennen die Browser-Route umgehen. Nur den
                # lesenden Preisrouter auch am lokalen Testserver bereitstellen.
                path = urlparse(self.path).path
                if path.startswith("/api/v1/prices/historical/"):
                    response = client.get(self.path)
                    self.send_response(response.status_code)
                    for key in ("content-type", "content-disposition"):
                        if key in response.headers:
                            self.send_header(key, response.headers[key])
                    self.send_header("Content-Length", str(len(response.content)))
                    self.end_headers()
                    self.wfile.write(response.content)
                    return
                super().do_GET()
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root / "frontend/dist")))
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        origin = "http://127.0.0.1:" + str(server.server_port)
        calls, errors, external, held, collected, held_continue = [], [], [], [], [], []
        hold_plan = [True]
        hold_continue = [False]
        def respond(route):
            request = route.request
            parsed = urlparse(request.url)
            if parsed.netloc != urlparse(origin).netloc:
                external.append(parsed.hostname)
                route.abort()
            elif parsed.path.startswith("/api/v1/prices/historical"):
                if parsed.path.endswith("/plan") and hold_plan[0]:
                    held.append(route)
                    return
                if parsed.path.endswith("/continue") and hold_continue[0]:
                    held_continue.append(route)
                    return
                body = json.loads(request.post_data) if request.post_data else None
                calls.append({"method": request.method, "path": parsed.path, "body": body})
                request_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                response = client.request(request.method, request_path, content=request.post_data, headers={"Content-Type": "application/json"})
                if request.method == "POST" and (parsed.path.endswith("/previews") or parsed.path.endswith("/continue")):
                    assert response.status_code == 200, response.text
                    collected.append(response.json()["data"])
                route.fulfill(status=response.status_code, body=response.content, content_type="application/json")
            elif parsed.path in {"/api/v1/prices/market-observations", "/api/v1/prices/market-observations/refresh"}:
                body = json.loads(request.post_data) if request.post_data else None
                calls.append({"method": request.method, "path": parsed.path, "body": body})
                outcome = {"observations": [], "attempted_requests": 0, "skipped_assets": [],
                           "status": "idle", "request_id": None, "reason": None}
                if request.method == "GET":
                    outcome.update(exchange_products={"BUSD": {"rule": "exchange-products/1",
                                   "sources": ["binance"], "provider_id": "coingecko:binance-usd"}},
                                   exchange_gaps={"MXC": [{"source": "pionex", "role": "asset", "count": 1,
                                                          "problem": "migration_unverified"}]})
                if request.method == "POST":
                    assert parsed.path.endswith("/refresh")
                    assert body["max_requests"] == 1 and body["assets"] == ["BTC"]
                    assert UUID(body["request_id"]).version == 4
                    outcome.update(status="partial", request_id=body["request_id"], attempted_requests=1,
                                   skipped_assets=["BTC"], reason="market_budget_exhausted")
                route.fulfill(status=200, json={"status": "ok", "data": outcome, "errors": [], "warnings": []})
            elif parsed.path.startswith("/api/"):
                if not fixture.handle(route):
                    fixture.send(route, {})
            else:
                route.continue_()
        expect.set_options(timeout=60000)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=args.browser_executable)
            context = browser.new_context(viewport={"width": 1440, "height": 1000}, service_workers="block", reduced_motion="reduce")
            context.route("**/*", respond)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin + "/#dashboard?tab=holdings", wait_until="domcontentloaded")
            page.get_by_text("Börsenprodukte · 1 bestätigt · 1 offen", exact=True).click()
            products = page.get_by_role("table", name="Bestätigte Börsenprodukte")
            expect(products.get_by_role("rowheader", name="BUSD")).to_be_visible()
            expect(products.get_by_text("coingecko:binance-usd")).to_be_visible()
            expect(page.get_by_text("Wechsel zum neuen Token-Vertrag nicht belegt", exact=False)).to_be_visible()
            page.get_by_role("searchbox", name="Liste durchsuchen").fill("MXC")
            expect(page.get_by_text("Börsenprodukte · 0 bestätigt · 1 offen", exact=True)).to_be_visible()
            expect(products).to_have_count(0)
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 1000})
                page.goto(origin + "/#portfolio?tab=expert", wait_until="domcontentloaded")
                cache_panel = page.get_by_role("region", name="V1-Preiscache", exact=True)
                expect(cache_panel).to_be_visible()
                expect(cache_panel.get_by_text("Übernahme gesperrt:", exact=False)).to_be_visible()
                blocked_button = cache_panel.get_by_role("button", name="Importieren", exact=True)
                expect(blocked_button).to_be_disabled()
                blocked_button.evaluate("button => button.click()")
                cache_panel.get_by_role("link", name="Historische EUR-Preise planen und manuell belegen").click()
                expect(page.get_by_role("region", name="EUR-Preise ermitteln", exact=True)).to_be_visible()
                assert not [call for call in fixture.calls if call[0] == "POST" and call[1] == "/api/v1/prices/import/v1-fx-cache"]
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.goto(origin + "/#portfolio?tab=prices&year=all", wait_until="domcontentloaded")
            region = page.get_by_role("region", name="EUR-Preise ermitteln", exact=True)
            expect(region).to_be_visible()
            market = region.get_by_role("region", name="Manueller Portfolio-Kursabruf", exact=True)
            expect(market.get_by_role("heading", name="Manueller Portfolio-Kursabruf", exact=True)).to_be_visible()
            expect(market.get_by_text("Die Steuerbewertung behält ihre belegten Kurse.", exact=False)).to_be_visible()
            assert not [call for call in calls if call["method"] == "POST" and "market-observations" in call["path"]]
            market_budget = market.get_by_label("HTTP-Budget für Marktbeobachtung", exact=True)
            market_action = market.get_by_role("button", name="Marktkurse abrufen", exact=True)
            market_budget.fill("13")
            expect(market_action).to_be_disabled()
            market_budget.fill("1")
            market.get_by_label("Asset-Kürzel für Marktbeobachtung (optional)", exact=True).fill("BTC")
            market_action.click()
            expect(market.get_by_text("Das HTTP-Budget ist ausgeschöpft.", exact=False)).to_be_visible()
            assert len([call for call in calls if call["method"] == "POST" and call["path"].endswith("/refresh")]) == 1
            assert not [call for call in fixture.calls
                        if call[0] == "POST" and call[1] in {"/api/v1/prices/backfill/current-portfolio", "/api/v1/pipeline/rebuild"}]
            assert not provider_calls and service._revision() == before
            expect(region.get_by_role("combobox", name="Preisumfang", exact=True)).to_have_value("all_observed")
            region.get_by_label("HTTP-Anfragen pro Abschnitt", exact=True).fill("2")
            expect(region.get_by_label("Gesamtes HTTP-Budget", exact=True)).to_have_value("200")
            auto_continue = region.get_by_role("checkbox", name="Ausstehende Abschnitte automatisch fortsetzen", exact=True)
            expect(auto_continue).to_be_checked()
            auto_continue.uncheck()
            expect(region.get_by_role("button", name="Kurse abrufen und Vorschau berechnen", exact=True)).to_have_count(0)
            region.get_by_role("button", name="Preisbedarf planen", exact=True).click()
            expect(region.get_by_role("status")).to_contain_text("Preisbedarf planen läuft")
            assert not provider_calls
            hold_plan[0] = False
            for route in held:
                respond(route)
            expect(region.get_by_text("28 fehlende Asset-Tagespreise", exact=False)).to_be_visible()
            expect(region.get_by_text("In der importierten Datenbasis sind nur", exact=False)).to_be_visible()
            region.get_by_role("button", name="Nächste Planseite", exact=True).click()
            expect(region.get_by_label("Planseiten")).to_contain_text("26–29 von 29")
            assert not provider_calls, "Planpagination darf keine Providerabfrage starten"
            expect(region.get_by_role("button", name="Kurse abrufen und Vorschau berechnen", exact=True)).to_be_disabled()
            assert service._revision() == before
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                if width <= 820:
                    expect(page.locator("#main-navigation")).to_be_hidden()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(args.output / f"plan-{width}.png"), full_page=True)
            region.get_by_role("checkbox", name="Externe Preis- und", exact=False).check()
            region.get_by_role("button", name="Kurse abrufen und Vorschau berechnen", exact=True).click()
            expect(region.get_by_role("heading", name="Gespeicherte Preisvorschau")).to_be_visible()
            expect(region.get_by_text("25 belegte EUR-Preise", exact=False)).to_be_visible()
            year_table = region.get_by_role("table", name="Importierte Ereignisse und Preisabdeckung je Jahr", exact=True)
            expect(year_table.get_by_role("columnheader", name="Bereits abgedeckt", exact=True)).to_be_visible()
            expect(year_table.get_by_role("columnheader", name="In Vorschau belegt", exact=True)).to_be_visible()
            year_rows = year_table.locator("tbody tr")
            assert sum(int(row.get_by_role("cell").nth(3).inner_text()) for row in year_rows.all()) == 1
            assert sum(int(row.get_by_role("cell").nth(4).inner_text()) for row in year_rows.all()) == 25
            assert len(provider_calls) == 2
            assert service._revision() == before
            apply = region.get_by_role("button", name="Preise und Neuberechnung übernehmen", exact=True)
            expect(apply).to_be_disabled()
            expect(region.get_by_text("2 noch nicht abgerufen", exact=False)).to_be_visible()
            expect(region.get_by_role("button", name="Nächsten Preisabschnitt abrufen", exact=True)).to_be_disabled()
            region.get_by_role("checkbox", name="Weitere externe Preis-", exact=False).check()
            region.get_by_role("button", name="Nächsten Preisabschnitt abrufen", exact=True).click()
            expect(region.get_by_text("27 belegte EUR-Preise", exact=False)).to_be_visible()
            expect(region.get_by_text("0 noch nicht abgerufen", exact=False)).to_be_visible()
            assert len(provider_calls) == 4 and service._revision() == before
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                if width <= 820:
                    expect(page.locator("#main-navigation")).to_be_hidden()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(args.output / f"preview-{width}.png"), full_page=True)
            with page.expect_download() as downloaded:
                region.get_by_role("link", name="Jahres-CSV und Belege als ZIP", exact=True).click()
            archive_bytes = Path(downloaded.value.path()).read_bytes()
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                assert archive.testzip() is None
                assert len(json.loads(archive.read("report.json"))["preview"]["rows"]) == 29
                assert sum(len(list(csv.DictReader(io.StringIO(archive.read(f"{year}/preise.csv").decode())))) for year in (2023, 2024, 2025)) == 29
            (args.output / "synthetic-year-report.zip").write_bytes(archive_bytes)
            assert service._revision() == before and len(provider_calls) == 4
            page.reload(wait_until="domcontentloaded")
            expect(region.get_by_role("button", name="Abrufstatus prüfen", exact=True)).to_be_visible()
            region.get_by_role("button", name="Abrufstatus prüfen", exact=True).click()
            expect(region.get_by_text("27 belegte EUR-Preise", exact=False)).to_be_visible()
            region.get_by_label("Freigebende Person", exact=True).fill("Synthetische Browserpruefung")
            region.get_by_role("checkbox", name="Die ausgewiesenen EUR-Preise", exact=False).check()
            expect(apply).to_be_disabled()
            region.get_by_role("checkbox", name="Die gezeigte Neuberechnung", exact=False).check()
            apply.click()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen")).to_be_visible()
            assert any(price.price_eur == Decimal("138") for price in store.list_price_points())
            assert len(provider_calls) == 4
            # Echter preis-ID-gebundener Originalreader nach synthetischem Apply.
            applied_preview = service.get(next(item["id"] for item in service.recent() if item["applied"]))
            history = region.locator("summary").filter(has_text="Gespeicherte Preisvorschauen")
            history.click()
            stale = next(item for item in service.recent(include_applicability=True) if item["applicability"] == "stale")
            history_region = region.get_by_role("region", name="Gespeicherte Preisvorschauen", exact=True)
            stale_row = history_region.get_by_role("listitem", name="Preisvorschau " + stale["id"], exact=True)
            requests_before_archive = len(calls)
            stale_row.get_by_role("button", name=re.compile("Archiv · früherer Datenstand")).click()
            expect(region.get_by_role("heading", name="Kursvorschau im Archiv", exact=True)).to_be_visible()
            expect(region.get_by_role("button", name="Aktuellen Preisbedarf planen", exact=True)).to_be_enabled()
            expect(region.get_by_role("button", name="Preise und Neuberechnung übernehmen", exact=True)).to_have_count(0)
            expect(region.get_by_role("button", name="Offene Abrufe erneut versuchen", exact=True)).to_have_count(0)
            expect(region.get_by_role("link", name="Jahres-CSV und Belege als ZIP", exact=True)).to_be_visible()
            assert all(call["method"] == "GET" for call in calls[requests_before_archive:])
            applied_row = history_region.get_by_role("listitem", name="Preisvorschau " + applied_preview["id"], exact=True)
            applied_row.get_by_role("button", name=re.compile("übernommen")).click()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen", exact=True)).to_be_visible()
            history.click()
            bound = applied_preview["price_bindings"][0]
            import_start, import_provider_start = len(calls), len(provider_calls)
            import_prices = store.list_price_points()
            import_decisions = store.list_review_decisions()
            region.locator("summary").filter(has_text="Originalzuordnung der übernommenen Preise").click()
            binding_select = region.get_by_role("combobox", name="Übernommene Preiszeile", exact=True)
            binding_select.select_option(bound["price_id"])
            assert not [call for call in calls[import_start:] if "/prices/" in call["path"]]
            region.get_by_role("button", name="Importbelege prüfen", exact=True).click()
            original_group = region.get_by_role("group", name="Originalbindung der Preiszeile", exact=True)
            expect(original_group.get_by_text("Importbindung dieser Preis-ID bestätigt.", exact=False)).to_be_visible()
            expect(original_group.get_by_text("Beobachtungs- und Veröffentlichungszeiten: nicht geprüft.", exact=True)).to_be_visible()
            original_href = original_group.get_by_role("link").first.get_attribute("href")
            response = client.get(original_href)
            assert response.status_code == 200
            sha = original_href.rsplit("/", 1)[1]
            assert hashlib.sha256(response.content).hexdigest() == sha
            with page.expect_download() as downloaded:
                original_group.get_by_role("link").first.click()
            assert Path(downloaded.value.path()).read_bytes() == response.content
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
                original_group.scroll_into_view_if_needed()
                page.screenshot(path=str(args.output / f"import-original-{width}.png"), full_page=True)
            assert not [call for call in calls[import_start:] if call["method"] != "GET"]
            assert len(provider_calls) == import_provider_start and store.list_price_points() == import_prices
            assert store.list_review_decisions() == import_decisions
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.reload(wait_until="domcontentloaded")
            expect(region.get_by_role("combobox", name="Jahr", exact=True)).to_have_value("all")
            region.locator("summary").filter(has_text="Gespeicherte Preisvorschauen").click()
            region.get_by_role("button", name="übernommen", exact=False).click()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen")).to_be_visible()
            region.locator("summary").filter(has_text="Preisquellen zuordnen").click()
            original_mint = "Ab" + "1" * 30
            region.get_by_label("Asset-Kennung", exact=True).fill(original_mint)
            region.get_by_label("CoinGecko-ID", exact=True).fill("synthetic-token")
            region.get_by_label("Netzwerk", exact=True).fill("solana")
            region.get_by_label("Contractadresse", exact=True).fill(original_mint)
            region.get_by_label("Token-Dezimalstellen", exact=True).fill("9")
            region.get_by_role("button", name="Preiszuordnung speichern", exact=True).click()
            expect(region.get_by_text("Preiszuordnung gespeichert.", exact=False)).to_be_visible()
            mapping = service.mappings()[original_mint.upper()]
            assert mapping["solana_mint"] == original_mint
            assert mapping["coingecko_id"] == "synthetic-token"
            assert (mapping["network"], mapping["contract_address"], mapping["decimals"]) == ("solana", original_mint, 9)
            region.get_by_role("combobox", name="Vorhandene Preiszuordnung", exact=False).select_option(original_mint.upper())
            expect(region.get_by_label("Netzwerk", exact=True)).to_have_value("solana")
            expect(region.get_by_label("Contractadresse", exact=True)).to_have_value(original_mint)
            expect(region.get_by_label("Token-Dezimalstellen", exact=True)).to_have_value("9")
            assert len(provider_calls) == 4, "Eine Preiszuordnung darf keine Anbieteranfrage starten"
            region.get_by_role("combobox", name="Jahr", exact=True).select_option("2024")
            expect(page).to_have_url(re.compile(r"[?&]year=2024(?:&|$)"))
            page.reload(wait_until="domcontentloaded")
            expect(region.get_by_role("combobox", name="Jahr", exact=True)).to_have_value("2024")
            assert source_snapshot() == original_sources and len(store.list_canonical_events()) == 29

            # Erst nach dem unveraenderten 29-Ereignisse-Ablauf neue, getrennte Gebuehren anlegen.
            wsol_mint = "So11111111111111111111111111111111111111112"
            fee_count = 3
            fee_batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc", filename="synthetic-native-sol-fees.json"))
            for index in range(fee_count):
                fee_raw = store.add_raw_object(fee_batch.batch_id, RawObjectCreate(payload_json=json.dumps({"mint": wsol_mint, "history_mapper_version": "2", "synthetic": True})))
                store.add_canonical_event(CanonicalEventCreate(source="solana_rpc", source_ref=f"synthetic-native-sol-fee-{index}",
                    raw_object_id=fee_raw.raw_object_id, event_time=datetime(2024, 6, 2, 12, tzinfo=timezone.utc) + timedelta(days=index),
                    event_type="fee", asset="SOL", quantity=Decimal("0.000005")))
            automatic_sources = source_snapshot()
            automatic_revision = service._revision()
            existing_prices = store.list_price_points()
            automatic_calls_start, automatic_provider_start, automatic_previews_start = len(calls), len(provider_calls), len(collected)
            automatic_fallback[0] = True
            hold_continue[0] = True
            page.reload(wait_until="domcontentloaded")
            expect(auto_continue).to_be_checked()
            region.get_by_role("combobox", name="Preisumfang", exact=True).select_option("tax_required")
            region.get_by_label("Asset", exact=True).fill("SOL")
            region.get_by_label("HTTP-Anfragen pro Abschnitt", exact=True).fill("2")
            region.get_by_label("Gesamtes HTTP-Budget", exact=True).fill("10")
            region.get_by_role("button", name="Preisbedarf planen", exact=True).click()
            expect(region.get_by_text(f"{fee_count} fehlende Asset-Tagespreise", exact=False)).to_be_visible()
            assert len(provider_calls) == automatic_provider_start
            initial_collect = region.get_by_role("button", name="Kurse abrufen und Vorschau berechnen", exact=True)
            expect(initial_collect).to_be_disabled()
            consent = region.get_by_role("checkbox", name="Externe Preis- und", exact=False)
            expect(consent).not_to_be_checked()
            expect(consent).to_have_accessible_name(re.compile(r"gesamten Budget von 10 HTTP-Anfragen.*automatisch fortgesetzt.*Kein automatischer Import"))
            consent.check()
            initial_collect.click()
            expect(region.get_by_text(f"{fee_count} noch nicht abgerufen", exact=False)).to_be_visible()
            expect(region.get_by_text("Alternative Zeitpunkte oder eine nachgewiesene native SOL-Referenz", exact=False).first).to_be_visible()
            expect(region.get_by_text("Aktueller Abschnitt: 2", exact=False)).to_be_visible()
            expect(region.get_by_role("status").filter(has_text="Gesamt-HTTP: 2 / 10")).to_be_visible()
            page.wait_for_function("document.querySelector('[aria-label=\"EUR-Preise ermitteln\"]').getAttribute('aria-busy') === 'true'")
            assert len(held_continue) == 1, "Die Fortsetzung muss ohne weiteren Klick starten"
            first = collected[-1]
            assert first["query"]["scope"] == "tax_required" and first["query"]["strategy"] == "automatic"
            assert first["query"]["max_requests"] == 2 and first["max_total_requests"] == 10
            assert first["prices_count"] == 0 and first["pending_count"] == fee_count
            assert first["requests_started"] == first["section_requests_started"] == 2
            assert first["collection_complete"] is False
            assert all(row["status"] == "pending" and row["lookup_stage"] == "fallback" for row in first["rows"])
            assert not any(call["path"].endswith("/apply") for call in calls[automatic_calls_start:])
            assert store.list_price_points() == existing_prices and source_snapshot() == automatic_sources
            hold_continue[0] = False
            for route in held_continue:
                respond(route)
            expect(region.get_by_text(f"{fee_count} belegte EUR-Preise", exact=False)).to_be_visible()
            expect(region).to_have_attribute("aria-busy", "false")
            expect(region.get_by_text("0 noch nicht abgerufen", exact=False)).to_be_visible()
            expect(region.get_by_text("Gesamt-HTTP: 3 / 10", exact=False)).to_be_visible()
            expect(region.get_by_text("Letzter Abschnitt: 1 HTTP-Anfragen", exact=False)).to_be_visible()
            expect(region.get_by_text("Belegte native SOL-Preisreferenz", exact=False)).to_have_count(fee_count)
            expect(apply).to_be_disabled()
            expect(region.get_by_label("Freigebende Person", exact=True)).to_have_value("")
            expect(region.get_by_role("checkbox", name="Die ausgewiesenen EUR-Preise", exact=False)).not_to_be_checked()
            expect(region.get_by_role("checkbox", name="Die gezeigte Neuberechnung", exact=False)).not_to_be_checked()
            final = collected[-1]
            assert len(collected) - automatic_previews_start == 2
            assert final["parent_preview_id"] == first["id"] and final["id"] != first["id"]
            assert final["requests_started"] == 3 and final["section_requests_started"] == 1
            assert final["prices_count"] == fee_count and final["pending_count"] == final["open_count"] == 0
            assert final["collection_complete"] is True and final["applied"] is False
            assert final["fx_series"] == first["fx_series"]
            for row in final["rows"]:
                assert row["provider_id"] == "solana:" + wsol_mint
                assert row["resolved_provider_id"] == "coingecko:solana" and row["status"] == "fetched"
                assert ":coingecko:solana:day:" in row["source"]
                assert [attempt["search"] for attempt in row["lookup_attempts"]] == ["primary", "nearby", "native_sol"]
                assert row["lookup_attempts"][-1]["status"] == "fetched"
            automatic_calls = calls[automatic_calls_start:]
            collection_calls = [call for call in automatic_calls if call["body"] and "request_id" in call["body"]]
            assert len(collection_calls) == 2
            assert collection_calls[1]["path"].endswith(f"/{first['id']}/continue")
            assert collection_calls[1]["body"] == {"request_id": final["id"], "preview_sha256": first["preview_sha256"],
                "confirm_external_request": True, "retry_open": False}
            assert not any(call["path"].endswith("/apply") for call in automatic_calls)
            automatic_provider_calls = provider_calls[automatic_provider_start:]
            assert len(automatic_provider_calls) == 3
            assert sum(call["host"] == "api.frankfurter.dev" for call in automatic_provider_calls) == 1
            primary, fallback = [call["coins"] for call in automatic_provider_calls if call["host"] == "coins.llama.fi"]
            assert set(primary) == {"solana:" + wsol_mint}
            assert set(fallback) == {"solana:" + wsol_mint, "coingecko:solana"}
            assert store.list_price_points() == existing_prices and service._revision() == automatic_revision
            assert source_snapshot() == automatic_sources
            saved_id = page.evaluate("sessionStorage.getItem('steuerreport:historical-price-request')")
            assert saved_id == final["id"] and re.fullmatch(r"[a-f0-9-]{36}", saved_id)
            table = region.get_by_role("table", name="Historische EUR-Preisbedarfe und Belege", exact=True)
            expect(table.get_by_text("Zeitpunkt laut Beleg", exact=False).first).to_be_visible()
            expect(table.get_by_text("USD/EUR-Quelltag", exact=False).first).to_be_visible()
            first_identity = table.locator("tbody tr").first.locator("td").first
            expect(first_identity).to_contain_text("coingecko:solana")
            expect(first_identity).not_to_contain_text("solana:" + wsol_mint)
            table.locator("summary").filter(has_text="Technische Abrufversuche").first.click()
            expect(table.get_by_text("Versuch 3:", exact=False).first).to_contain_text("native_sol")
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                if width <= 820:
                    expect(page.locator("#main-navigation")).to_be_hidden()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), ("auto-fallback", width)
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(args.output / f"auto-fallback-{width}.png"), full_page=True)
            page.set_viewport_size({"width": 1440, "height": 1000})
            saved = region.locator("summary").filter(has_text="Gespeicherte Preisvorschauen")
            if not saved.evaluate("node => node.parentElement.open"):
                saved.click()
            saved_applied = region.get_by_role("button", name=re.compile("übernommen")).first
            saved_applied.click()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen", exact=True)).to_be_visible()
            with store.connect() as con:
                decision_id, raw_decision = con.execute(
                    "select id, payload_json from review_decisions where starts_with(id, 'historical-price:')"
                ).fetchone()
                damaged = json.loads(raw_decision)
                damaged["payload"]["preview_sha256"] = "0" * 64
                con.execute("update review_decisions set payload_json=? where id=?", [json.dumps(damaged), decision_id])
                decision_before = con.execute("select * from review_decisions order by id").fetchall()
            prices_before = store.list_price_points()
            calls_before, provider_before = len(calls), len(provider_calls)
            saved_applied.click()
            expect(region.get_by_role("alert")).to_contain_text("Übernahmenachweis passt nicht unverändert")
            integrity_heading = region.get_by_role("heading", name="Prüfstand nicht mehr bestätigt", exact=True)
            expect(integrity_heading).to_be_visible()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen", exact=True)).to_have_count(0)
            expect(region.get_by_role("button", name=re.compile("Nachweis ungeklärt"))).to_be_visible()
            expect(region.get_by_role("link", name="Jahres-CSV und Belege als ZIP", exact=True)).to_have_count(0)
            assert all(call["method"] == "GET" for call in calls[calls_before:])
            assert len(provider_calls) == provider_before and store.list_price_points() == prices_before
            with store.connect() as con:
                assert con.execute("select * from review_decisions order by id").fetchall() == decision_before
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), ("apply-binding", width)
                integrity_heading.scroll_into_view_if_needed()
                page.screenshot(path=str(args.output / f"apply-binding-{width}.png"), full_page=True)
            # Only the disposable fixture is restored; the application must re-read, not repair it.
            with store.connect() as con:
                con.execute("update review_decisions set payload_json=? where id=?", [raw_decision, decision_id])
            region.get_by_role("button", name=re.compile("Nachweis ungeklärt")).click()
            expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen", exact=True)).to_be_visible()
            expect(region.get_by_role("link", name="Jahres-CSV und Belege als ZIP", exact=True)).to_be_visible()
            region.get_by_role("button", name=re.compile(rf" · {final['prices_count']} Preise · Vorschau$")).first.click()
            expect(region.get_by_role("heading", name="Gespeicherte Preisvorschau", exact=True)).to_be_visible()
            region.get_by_label("Freigebende Person", exact=True).fill("Synthetische Bindungspruefung")
            region.get_by_role("checkbox", name="Die ausgewiesenen EUR-Preise", exact=False).check()
            region.get_by_role("checkbox", name="Die gezeigte Neuberechnung", exact=False).check()
            apply_button = region.get_by_role("button", name="Preise und Neuberechnung übernehmen", exact=True)
            expect(apply_button).to_be_enabled()
            fake_id = "historical-price:" + final["id"]
            damaged.update(decision_id=fake_id, scope="historical_prices:" + final["id"],
                           evidence_ref="api:/api/v1/prices/historical/previews/" + final["id"])
            with store.connect() as con:
                con.execute("insert into review_decisions values (?, ?, ?, ?)",
                            [fake_id, json.dumps(damaged), datetime.fromisoformat(damaged["created_at"]), None])
                decision_before = con.execute("select * from review_decisions order by id").fetchall()
            calls_before = len(calls)
            apply_button.click()
            expect(region.get_by_role("heading", name="Prüfstand nicht mehr bestätigt", exact=True)).to_be_visible()
            expect(apply_button).to_be_disabled()
            expect(region.get_by_label("Freigebende Person", exact=True)).to_be_disabled()
            expect(region.get_by_role("checkbox", name="Die ausgewiesenen EUR-Preise", exact=False)).not_to_be_checked()
            assert sum(call["method"] == "POST" for call in calls[calls_before:]) == 1
            assert len(provider_calls) == provider_before and store.list_price_points() == prices_before
            with store.connect() as con:
                assert con.execute("select * from review_decisions order by id").fetchall() == decision_before
            # Recent-Proben erst nach den unveraenderten Workflow- und Bindungsfaellen.
            # Diese Faelle benoetigen den integrierten Listenvertrag, nicht den alten Backendstand.
            recent = region.get_by_role("region", name="Gespeicherte Preisvorschauen", exact=True)
            recent_calls_start, recent_provider_start = len(calls), len(provider_calls)
            recent_prices_before = store.list_price_points()
            recent_sources_before = source_snapshot()
            with store.connect() as con:
                recent_decisions_before = con.execute("select * from review_decisions order by id").fetchall()
            broken_id = "00000000-0000-4000-8000-000000000063"
            missing_id = "00000000-0000-4000-8000-000000000064"
            broken_directory = service._directory(broken_id)
            broken_directory.mkdir(mode=0o700)
            (broken_directory / "preview.json").write_bytes(b"{")
            service._directory(missing_id).mkdir(mode=0o700)

            def recent_row(identifier):
                return recent.get_by_role("listitem", name="Preisvorschau " + identifier, exact=True)

            recent.get_by_role("button", name="Liste aktualisieren", exact=True).click()
            expect(recent.get_by_text("Ein Teil der gespeicherten Vorschauen ist derzeit nicht prüfbar.", exact=False)).to_be_visible()
            for identifier in (final["id"], broken_id, missing_id):
                row = recent_row(identifier)
                expect(row.get_by_text("Preisanzahl unbekannt", exact=False)).to_be_visible()
                expect(row.get_by_text("Übernahme nicht bestätigt", exact=False)).to_be_visible()
                expect(row.get_by_role("button", name="Erneut prüfen", exact=False)).to_be_visible()
                assert "0 Preise" not in row.inner_text()
            expect(recent_row(first["id"]).get_by_role("button", name=re.compile(r" · 0 Preise · Vorschau$"))).to_be_visible()

            # Ausschliesslich die disponible Fixture beschaedigen und spaeter exakt wiederherstellen.
            recent_originals = {path: path.read_bytes() for path in service.root.glob("*/preview.json")}
            for path in recent_originals:
                path.chmod(0o600)
                path.write_bytes(b"{")
            recent.get_by_role("button", name="Liste aktualisieren", exact=True).click()
            expect(recent.get_by_text("Keine der gespeicherten Vorschauen ist derzeit prüfbar.", exact=False)).to_be_visible()
            expect(recent.get_by_text("Noch keine gespeicherte Preisvorschau.", exact=True)).to_have_count(0)
            expect(recent.get_by_text("Integrität und Importbindung geprüft.", exact=True)).to_have_count(0)
            for path, content in recent_originals.items():
                path.write_bytes(content)
                path.chmod(0o400)
            recent_row(first["id"]).get_by_role("button", name="Erneut prüfen", exact=False).click()
            expect(recent_row(first["id"]).get_by_role("button", name=re.compile(r" · 0 Preise · Vorschau$"))).to_be_visible()
            expect(region.get_by_role("heading", name="Prüfstand nicht mehr bestätigt", exact=True)).to_be_visible()

            # Globaler GET-Fehler darf den vorigen Mischbestand nicht als leere Liste ersetzen.
            previous_count = recent.get_by_role("listitem").count()

            def fail_recent(route):
                calls.append({"method": route.request.method, "path": "/api/v1/prices/historical/previews", "body": None})
                route.fulfill(status=503, content_type="application/json", body='{"status":"error","data":null,"errors":[]}')

            page.route("**/api/v1/prices/historical/previews?include_applicability=true", fail_recent)
            recent.get_by_role("button", name="Liste aktualisieren", exact=True).click()
            expect(recent.get_by_role("alert")).to_contain_text("konnten nicht gelesen werden")
            expect(recent.get_by_text("Vorheriger Listenstand", exact=False)).to_be_visible()
            expect(recent.get_by_role("listitem")).to_have_count(previous_count)
            expect(recent.get_by_text("Integrität und Importbindung geprüft.", exact=True)).to_have_count(0)
            expect(recent.get_by_text("Noch keine gespeicherte Preisvorschau.", exact=True)).to_have_count(0)
            page.unroute("**/api/v1/prices/historical/previews?include_applicability=true", fail_recent)
            recent.get_by_role("button", name="Liste aktualisieren", exact=True).click()
            expect(recent.get_by_role("alert")).to_have_count(0)
            expect(recent_row(first["id"]).get_by_role("button", name=re.compile(r" · 0 Preise · Vorschau$"))).to_be_visible()
            assert page.url.endswith("#portfolio?tab=prices&year=2024&asset=SOL")
            assert all(call["method"] == "GET" for call in calls[recent_calls_start:])
            assert len(provider_calls) == recent_provider_start and store.list_price_points() == recent_prices_before
            assert source_snapshot() == recent_sources_before
            with store.connect() as con:
                assert con.execute("select * from review_decisions order by id").fetchall() == recent_decisions_before
            for width in (390, 768, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), ("recent", width)
                recent.scroll_into_view_if_needed()
                page.screenshot(path=str(args.output / f"recent-{width}.png"), full_page=True)
            page.wait_for_load_state("networkidle")
            assert not external and not errors, (external, errors)
            v1_result = check_v1_originals(context, state, origin, args.output, provider_calls)
            assert not external and not errors, (external, errors)
            context.close()
            browser.close()
        report = {"passed": True, "actual_price_router": True, "provider_boundary": "httpx.MockTransport", "real_external_requests": 0,
                  "v1_originals": v1_result,
                  "mock_provider_calls": len(provider_calls), "canonical_events_unchanged": source_snapshot() == automatic_sources,
                  "raw_objects_unchanged": source_snapshot()["raw"] == automatic_sources["raw"],
                  "initial_events": 29, "additional_native_sol_fee_events": fee_count,
                  "automatic_fallback": {"scope": "tax_required", "strategy": "automatic", "section_budget": 2, "total_budget": 10,
                      "sections": 2, "http_requests": 3, "fx_requests": 1, "resolved_provider_id": "coingecko:solana", "auto_applied": False},
                  "viewports": [390, 768, 1280, 1440], "screenshots": 26,
                  "import_original_guard": {"explicit_get_only": True, "exact_original_download": True,
                      "price_and_review_rows_unchanged": True, "time_and_method_not_admitted": True,
                      "four_widths_no_overflow": True},
                  "recent_guard": {"mixed_and_all_unavailable_visible": True, "missing_and_invalid_json_visible": True,
                      "verified_zero_distinguished_from_unknown": True, "global_error_keeps_stale_list": True,
                      "read_only_revalidation_recovers_row": True, "previous_preview_context_preserved": True,
                      "post_requests": 0, "provider_requests": 0, "source_and_decision_rows_unchanged": True},
                  "apply_binding_guard": {"read_error_visible": True, "previous_success_label_removed": True,
                      "read_case_post_requests": 0, "provider_requests": 0,
                      "reads_preserve_test_decisions": True, "price_rows_unchanged": True,
                      "successful_revalidation_restores_status": True, "unapplied_controls_blocked": True,
                      "unapplied_case_rejected_post_requests": 1},
                  "checks": ["loading_not_empty", "all_observed_transfers_and_fee_independent", "planning_and_pagination_read_only", "collection_not_limited_to_visible_page", "three_years", "fixed_eur_coverage", "original_mint_binding", "explicit_external_consent", "preview_isolated", "manual_sections_opt_out", "limited_section_and_cumulative_continue", "two_approvals_required", "complete_year_zip", "reload_status_no_refetch", "atomic_apply", "reload_year_and_saved_preview", "mapping_ui_roundtrip_preserves_original_mint", "year_url_roundtrip", "automatic_tax_required_pending_continue", "primary_missing_nearby_native_sol_fallback", "actual_resolved_provider_visible", "continue_reuses_fx", "no_automatic_apply", "raw_and_canonical_preserved", "auto_fallback_four_widths_no_overflow"], "browser_errors": errors}
        (args.output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))


def check_v1_originals(context, state, origin, output, provider_calls):
    """Echte Cache-/Kursrouten, ein eigener synthetischer Bestand und zwei lokale Originale."""
    from contextlib import closing
    import sqlite3

    from fastapi.testclient import TestClient
    from playwright.sync_api import expect
    from steuerreport_v2.api.app import create_app
    from steuerreport_v2.contracts.events import CanonicalEventCreate
    from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
    from steuerreport_v2.db.duckdb_store import DuckDbStore

    cache = state / "imports" / "synthetic-v1.sqlite"
    with closing(sqlite3.connect(cache)) as con:
        con.execute("create table fx_cache (rate_date, base_ccy, quote_ccy, rate, source, source_rate_date)")
        con.executemany("insert into fx_cache values (?, ?, ?, ?, ?, ?)", [
            ("2024-01-01", "BTC", "USD", "100", "yahoo_finance_history:BTC-USD", "2024-01-01"),
            ("2023-12-29", "USD", "EUR", "0.9", "frankfurter_timeseries", "2023-12-29"),
        ])
        con.commit()
    before = cache.read_bytes()
    store = DuckDbStore(state / "separate-v1" / "finance.duckdb")
    batch = store.create_import_batch(ImportBatchCreate(source="synthetic"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json='{"network": "bitcoin", "asset": "BTC"}'))
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="first", event_type="reward", asset="BTC", quantity="1",
        event_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc), raw_object_id=raw.raw_object_id,
    ))
    originals = store.list_raw_objects(limit=None)
    events = store.list_canonical_events()
    yahoo = {"chart": {"error": None, "result": [{
        "meta": {"symbol": "BTC-USD", "currency": "USD", "dataGranularity": "1d",
                 "instrumentType": "CRYPTOCURRENCY", "exchangeTimezoneName": "UTC"},
        "timestamp": [1704067200], "indicators": {"quote": [{"close": [100]}]},
    }]}}
    fx = {"amount": 1, "base": "USD", "rates": {"2023-12-29": {"EUR": 0.9}}}
    requests, failures = [], []
    provider_start = len(provider_calls)

    def upload(document):
        return {"name": "synthetic.json", "mimeType": "application/json", "buffer": json.dumps(document).encode()}

    with TestClient(create_app(store)) as client:
        page = context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))

        def dispatch(route):
            request = route.request
            uri = urlparse(request.url)
            if uri.netloc != urlparse(origin).netloc or not uri.path.startswith((
                    "/api/v1/prices/historical/", "/api/v1/prices/import/v1-fx-cache")):
                route.fallback()
                return
            requests.append((request.method, uri.path))
            path = uri.path + ("?" + uri.query if uri.query else "")
            response = client.request(request.method, path, content=request.post_data,
                                      headers={"Content-Type": "application/json"})
            route.fulfill(status=response.status_code, body=response.content, content_type="application/json")

        page.route("**/api/v1/prices/**", dispatch)
        page.goto(origin + "/#portfolio?tab=prices&year=2024&asset=BTC", wait_until="domcontentloaded")
        region = page.get_by_role("region", name="EUR-Preise ermitteln", exact=True)
        region.get_by_role("button", name="Preisbedarf planen", exact=True).click()
        region.get_by_role("button", name="V1-Originale prüfen", exact=True).click()
        form = region.get_by_role("region", name="V1-Kursbelege prüfen", exact=True)
        check = form.get_by_role("button", name="Originale mit V1 abgleichen", exact=True)
        prepare = form.get_by_role("button", name="Isolierte V1-Kursvorschau erstellen", exact=True)
        expect(check).to_be_disabled()
        form.get_by_label("Yahoo-Tageskurs in USD").set_input_files(upload(yahoo))
        expect(check).to_be_disabled()
        assert not any("v1-fx-cache" in path for _, path in requests)
        second = form.get_by_label("Frankfurter-Wechselkurs USD/EUR", exact=True)
        second.set_input_files(upload(fx))
        check.click()
        expect(prepare).to_be_enabled()
        expect(form).to_contain_text("2023-12-29")
        second.set_input_files(upload({**fx, "rates": {"2023-12-29": {"EUR": 1}}}))
        expect(prepare).to_have_count(0)
        check.click()
        expect(form.get_by_role("alert")).to_contain_text("weichen vom V1-Cache ab")
        second.set_input_files(upload(fx))
        check.click()
        expect(prepare).to_be_enabled()
        for width in (390, 1280):
            page.set_viewport_size({"width": width, "height": 1000})
            form.scroll_into_view_if_needed()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), ("v1", width)
            page.screenshot(path=str(output / f"v1-originals-{width}.png"))
        assert not store.list_price_points() and not store.list_review_decisions()
        prepare.click()
        expect(region.get_by_text("V1-Originalbelege von Yahoo und Frankfurter.", exact=False)).to_be_visible()
        expect(region.get_by_text("UTC-Tagesreferenz · Uhrzeit unbelegt", exact=False)).to_be_visible()
        assert not store.list_price_points() and not store.list_review_decisions()
        apply = region.get_by_role("button", name="Preise und Neuberechnung übernehmen", exact=True)
        region.get_by_label("Freigebende Person", exact=True).fill("Synthetische Browserprüfung")
        region.get_by_role("checkbox", name="Die ausgewiesenen EUR-Preise", exact=False).check()
        expect(apply).to_be_disabled()
        region.get_by_role("checkbox", name="Die gezeigte Neuberechnung", exact=False).check()
        apply.click()
        expect(region.get_by_role("heading", name="Preisübernahme abgeschlossen")).to_be_visible()
        page.close()
    price, = store.list_price_points()
    assert price.price_eur == 90 and price.asset == "BTC"
    assert store.list_raw_objects(limit=None) == originals and store.list_canonical_events() == events
    assert cache.read_bytes() == before and not failures and len(provider_calls) == provider_start
    assert ("POST", "/api/v1/prices/import/v1-fx-cache") not in requests
    assert sum(path.endswith("/apply") for _, path in requests) == 1
    return {"actual_backend": True, "cache_preserved": True, "no_provider": True,
            "changed_file_invalidates_match": True, "two_approvals": True, "viewports": [390, 1280]}


if __name__ == "__main__":
    main()
