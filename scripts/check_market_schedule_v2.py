"""Prüft Tagesabruf und Verlauf mit synthetischen Daten und kontrolliertem Transport."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4


BASE = "/api/v1/prices/market-observations"


def data(client, suffix, payload=None):
    response = client.get(BASE + suffix) if payload is None else client.post(BASE + suffix, json=payload)
    assert response.status_code == 200, (suffix, response.status_code)
    return response.json()["data"]


def verify_request(case, client, *, coingecko=False):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = data(client, "/schedule")
        if status["latest_run"] and status["latest_run"]["status"] == "complete":
            break
        time.sleep(0.05)
    assert status["latest_run"]["trigger"] == "daily" and status["requests_today"] == 2, status
    quote, = data(client, "/history")["observations"]
    assert Decimal(quote["price_eur"]) == 108 and quote["provider_id"] == ("solana" if coingecko else "coingecko:solana")
    assert quote["provider"] == ("coingecko" if coingecko else "defillama")
    assert quote["observed_at"] == "2026-12-14T06:55:00Z" and quote["fetched_at"] == "2026-12-14T07:00:00Z"
    assert case.calls == ["api.coingecko.com" if coingecko else "coins.llama.fi", "api.frankfurter.dev"]


def browser_test(args, case, client, stack):
    from playwright.sync_api import expect, sync_playwright
    from ux_workspace_fixtures import WorkspaceFixture

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith(BASE):
                self.market_api()
            else:
                super().do_GET()

        def do_POST(self):
            assert self.path.startswith(BASE)
            self.market_api()

        def market_api(self):
            request = self.rfile.read(int(self.headers.get("content-length", 0)))
            response = client.request(self.command, self.path, content=request, headers={"Content-Type": "application/json"})
            if self.path == BASE + "/cancel" and response.status_code == 200:
                case.cancelled.set()
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            try:
                self.wfile.write(response.content)
            except (BrokenPipeError, ConnectionResetError):
                if self.command != "GET":  # Neue Ansichten dürfen einen veralteten Lesezugriff verwerfen.
                    raise

        def log_message(self, *args):
            pass

    fixture = WorkspaceFixture()
    fixture.fresh = True
    dist = args.dist or Path(__file__).resolve().parents[1] / "frontend/dist"
    assert (dist / "index.html").is_file()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(dist)))
    Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    origin = "http://127.0.0.1:" + str(server.server_port)
    errors = []

    def route_request(route):
        target = urlparse(route.request.url)
        if target.netloc != urlparse(origin).netloc:
            errors.append("Unerwartete externe Ressource")
            return route.abort()
        if target.path.startswith(BASE) or not target.path.startswith("/api/"):
            return route.continue_()
        if route.request.method != "GET":
            errors.append(target.path)
        if not fixture.handle(route):
            fixture.send(route, {})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=args.browser_executable)
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, service_workers="block", locale="de-DE", reduced_motion="reduce")
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", route_request)
        page.goto(origin + "/#portfolio?tab=prices&year=all", wait_until="domcontentloaded")
        page.get_by_text("Tagesabruf und Kursverlauf", exact=True).click()
        settings = page.get_by_role("region", name="Marktpreis-Zeitplan", exact=True)
        enable = settings.get_by_label("Täglich Marktkurse abrufen", exact=True)
        expect(enable).not_to_be_checked()
        expect(settings.get_by_text("Keine belegten Marktbeobachtungen", exact=False)).to_be_visible()
        assert not case.calls
        enable.check()
        settings.get_by_role("combobox", name="Kursanbieter für den Tagesabruf", exact=True).select_option("coingecko")
        settings.get_by_label("Zeitzone", exact=True).fill("Europe/Berlin")
        settings.get_by_label("Ortszeit", exact=True).fill("08:00")
        settings.get_by_label("HTTP-Anfragen je Tagesabruf", exact=True).fill("2")
        settings.get_by_label("Tageslimit für alle Marktbeobachtungen", exact=True).fill("5")
        settings.get_by_label("Asset-Kürzel im Zeitplan (optional)", exact=True).fill("SOL")
        activate = settings.get_by_role("button", name="Zeitplan aktivieren", exact=True)
        expect(activate).to_be_disabled()
        settings.get_by_label("Ich erlaube den täglichen Abruf", exact=False).check()
        activate.click()
        expect(settings.get_by_text("Nächster Termin", exact=False)).to_be_visible()
        assert not case.calls, "Speichern darf keine vorzeitige Anbieteranfrage auslösen"
        case.now += timedelta(minutes=5)
        verify_request(case, client, coingecko=True)
        settings.get_by_role("button", name="Stand neu lesen", exact=True).click()
        settings.get_by_role("button", name="Verlauf neu lesen", exact=True).click()
        table = settings.get_by_role("table", name="Marktbeobachtungen für SOL", exact=False)
        expect(table.get_by_text("108", exact=False)).to_be_visible()
        expect(table.get_by_text("coingecko:frankfurter", exact=False)).to_be_visible()
        expect(settings.get_by_role("link", name="Powered by CoinGecko")).to_have_attribute("href", "https://www.coingecko.com/en/api")
        expect(settings.get_by_text("2 von 5 HTTP-Anfragen", exact=False)).to_be_visible()
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 950})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            if width <= 820:
                expect(page.locator("#main-navigation")).to_be_hidden()
            if args.output:
                page.set_viewport_size({"width": width, "height": 2600})
                settings.evaluate("node => node.scrollIntoView({block: 'center'})")
                args.output.mkdir(parents=True, exist_ok=True)
                settings.screenshot(path=str(args.output / f"markt-{width}.png"), animations="disabled")
        manual = page.get_by_role("region", name="Manueller Portfolio-Kursabruf", exact=True)
        expect(manual.get_by_role("combobox", name="Kursanbieter für den Einzelabruf", exact=True)).to_have_value("defillama")
        case.resume.clear()
        try:
            manual.get_by_role("button", name="Marktkurse abrufen", exact=True).click()
            assert case.blocked.wait(10)
            manual.get_by_role("button", name="Marktpreisabruf abbrechen", exact=True).click()
            expect(manual.get_by_text("Abbruch angefordert", exact=False)).to_be_visible()
            assert case.cancelled.wait(10)
        finally:
            case.resume.set()
        expect(manual.get_by_text("Der Abruf wurde abgebrochen.", exact=False)).to_be_visible()
        enable.uncheck()
        settings.get_by_role("button", name="Ohne Automatik speichern", exact=True).click()
        expect(settings.get_by_text("Zeitplan gespeichert und ausgeschaltet.", exact=True)).to_be_visible()
        page.reload(wait_until="domcontentloaded")
        page.get_by_text("Tagesabruf und Kursverlauf", exact=True).click()
        expect(enable).not_to_be_checked()
        expect(table).to_be_visible()
        assert len(case.calls) == 3 and not errors, (case.calls, errors)
        browser.close()


@contextmanager
def local_service():
    """Reguläre App mit echtem ASGI-Lebenszyklus nur am Loopback im Prüfcontainer."""
    import httpx
    import uvicorn
    from steuerreport_v2.api.app import create_app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error", lifespan="on", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(timeout=20)
            assert not thread.is_alive()


def check_startup(case, state, store, market):
    directory = state / "market-observations"
    anchor = state / "market-observations.guard"
    with local_service() as client:
        assert not data(client, "/schedule")["settings"]["enabled"]
        data(client, "/schedule", {"settings": {"enabled": True, "max_requests": 2, "daily_limit": 2},
                                   "expected_revision": None, "confirm_external": True})
        assert not case.calls
    # Kalte Sicherung vor der ersten Reservierung.
    shutil.copytree(directory, state / "before")
    old_anchor = anchor.read_bytes()
    case.now += timedelta(minutes=5)
    with local_service() as client:
        # Der Tageslauf muss ohne einen einzigen Aufruf der gestarteten API ankommen.
        assert case.dispatched.wait(20)
        verify_request(case, client)
    with local_service() as client:
        assert data(client, "/schedule")["requests_today"] == 2
        stopped = data(client, "/refresh", {"request_id": str(uuid4())})
        assert stopped["attempted_requests"] == 0 and stopped["reason"] == "market_budget_exhausted"
        assert len(case.calls) == 2
    directory.rename(state / "latest")
    shutil.copytree(state / "before", directory)
    anchor.write_bytes(old_anchor)
    with local_service() as client:
        service = market.MarketObservationService(store)
        assert service.tick() is None
        status = data(client, "/schedule")
        assert status["recovery_key"] and not status["next_run_at"]
        assert client.post(BASE + "/refresh", json={"request_id": str(uuid4())}).status_code == 409
        resumed = data(client, "/schedule", {"settings": status["settings"], "expected_revision": status["revision"],
                                             "confirm_external": True, "confirm_recovery": status["recovery_key"]})
        assert resumed["requests_today"] == 60
        assert data(client, "/refresh", {"request_id": str(uuid4())})["attempted_requests"] == 0
        assert len(case.calls) == 2
    assert not case.blocked.is_set()


def run(args, state, stack):
    for key in list(os.environ):
        if key.startswith("STEUERREPORT_"):
            del os.environ[key]
    if args.docker:
        os.environ["STEUERREPORT_V2_ROOT"] = str(Path.cwd().resolve())
    profile = state / "profile.json"

    os.environ.update(STEUERREPORT_STATE_DIR=str(state), STEUERREPORT_PRIVATE_PROFILE=str(profile),
                      STEUERREPORT_PRIVATE_CONFIG_DIR=str(state / "configs"), STEUERREPORT_V2_DB=str(state / "test.duckdb"))

    if args.docker:
        from steuerreport_v2.container_entrypoint import initialize_state
        initialize_state()
    else:
        profile.write_text("{}\n")

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import httpx
    from steuerreport_v2.api.market_observations import build_market_observations_router
    from steuerreport_v2.contracts.events import CanonicalEventCreate
    from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
    from steuerreport_v2.contracts.request_limits import RequestLimitProfile
    from steuerreport_v2.db.duckdb_store import DuckDbStore
    from steuerreport_v2.domain import market_observations as market, market_schedule
    from steuerreport_v2.domain.external_http import managed_client
    from steuerreport_v2.domain.request_limits import RequestLimiter
    from steuerreport_v2.ledger.balance import BalanceLedgerBuilder

    case = SimpleNamespace(now=datetime(2026, 12, 14, 6, 55, tzinfo=UTC),
                           calls=[], dispatched=Event(), blocked=Event(), resume=Event(), cancelled=Event())
    case.resume.set()
    store = DuckDbStore(state / "test.duckdb")
    batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        payload_json=json.dumps({"network": "solana", "asset": "SOL", "is_native": True}),
    ))
    store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", raw_object_id=raw.raw_object_id, source_ref="test", event_time=case.now - timedelta(days=1),
        event_type="transfer", asset="SOL", quantity=Decimal("3.456"), account="synthetic-only",
    ))
    BalanceLedgerBuilder(store).rebuild()
    before = sha256(store.path.read_bytes()).digest()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return case.now.astimezone(tz) if tz else case.now.replace(tzinfo=None)

    def serve(request):
        case.calls.append(request.url.host)
        assert not request.content and request.method == "GET" and "authorization" not in request.headers
        if not case.resume.is_set():
            case.blocked.set()
            assert case.resume.wait(20)
        if request.url.host == "api.coingecko.com":
            assert request.url.path == "/api/v3/simple/price"
            assert dict(request.url.params) == {"ids": "solana", "vs_currencies": "usd", "include_last_updated_at": "true"}
            return httpx.Response(200, json={
                "solana": {"usd": 120, "last_updated_at": int((case.now - timedelta(minutes=5)).timestamp())},
            })
        if request.url.host == "coins.llama.fi":
            assert request.url.path == "/prices/current/coingecko:solana"
            return httpx.Response(200, json={"coins": {
                "coingecko:solana": {"price": 120, "timestamp": int((case.now - timedelta(minutes=5)).timestamp())},
            }})
        assert request.url.host == "api.frankfurter.dev" and dict(request.url.params) == {"from": "USD", "to": "EUR"}
        case.dispatched.set()
        return httpx.Response(200, json={"amount": 1, "base": "USD", "rates": {"2026-12-11": {"EUR": 0.9}}})

    limits = RequestLimiter(state_root=state)
    config = limits.read_config()
    limits.write_config(config.model_copy(update={"default_profile": RequestLimitProfile(
        requests_per_second=1000, requests_per_minute=60000, burst=1000, max_retries=1,
    )}), expected_revision=config.revision)
    stack.enter_context(patch.object(market, "datetime", Clock))
    stack.enter_context(patch.object(market_schedule, "CHECK_SECONDS", 0.05))
    stack.enter_context(patch.object(market, "managed_client", lambda **kw: managed_client(
        transport=httpx.MockTransport(serve), limiter=limits, **kw,
    )))
    if args.docker:
        check_startup(case, state, store, market)
    else:
        app = FastAPI()
        app.include_router(build_market_observations_router(store))
        with TestClient(app) as client:
            assert not data(client, "/schedule")["settings"]["enabled"] and not case.calls
            browser_test(args, case, client, stack)
        reopened = market.MarketObservationService(DuckDbStore(store.path))
        assert reopened.tick() is None
        assert len(reopened.history(30).observations) == 1
    assert len(case.calls) == (2 if args.docker else 3)
    assert sha256(store.path.read_bytes()).digest() == before
    print(json.dumps({"market_schedule": "passed", "mode": "docker" if args.docker else "browser",
                      "mock_requests": len(case.calls), "financial_bytes_unchanged": True, "replay_requests": 0}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker", action="store_true", help="Isolierter CI-Container ohne Netzwerk.")
    parser.add_argument("--browser-executable")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dist", type=Path)
    with TemporaryDirectory(prefix="market-schedule-") as directory, ExitStack() as context:
        run(parser.parse_args(), Path(directory), context)
