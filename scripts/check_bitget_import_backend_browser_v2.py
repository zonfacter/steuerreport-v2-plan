"""Bitget-Dateiassistent mit eigenem Testkonto und echtem, isoliertem Importdienst."""
from __future__ import annotations

import csv
import io
import os
import shutil
import socket
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def _csv(title, columns, *rows):
    data = io.StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow([title] + [""] * (len(columns) - 1))
    writer.writerow(columns)
    for row in rows:
        assert len(row) == len(columns)
        writer.writerow(row)
    return {"name": title + ".csv", "mimeType": "text/csv", "buffer": data.getvalue().encode()}


def _documents():
    time = "2025-01-01 03:00:00"
    columns = ["Order no.", "UID", "Coin", "Type", "Action", "Quantity", "Amount (USDT)"]
    for field in ("Fee", "Balance before action", "Balance after action", "Amount before freeze",
                  "Amount after freeze", "Pre-lock amount", "Amount locked"):
        columns.extend([field + " (Coin quantity)", field + " (USDT)"])
    columns.append("Creation timestamp (+8 UTC)")
    book = _csv(
        "Spot Financial Record", columns,
        [101, 309, "DEMO", "Trading", "ORDER_DEALT_IN", 5, 29, "-0.005", "-0.03", 11, 0,
         "4.995", 0, 0, 0, 0, 0, 0, 0, 0, 0, time],
        [103, 309, "USDT", "Trading", "ORDER_DEALT_FROZEN_OUT", -30, -30, 0, 0, 11, 11,
         0, 0, 0, 0, -30, -30, 0, 0, 0, 0, time],
    )
    trades = _csv(
        "Spot Trading History",
        ["id", "UID", "Trading pair", "Coin", "Action", "Type", "Executed price", "Quantity",
         "Transacted amount", "Fee deducted in", "Fee", "Fee (in USDT)",
         "Timestamp UTC+8 (Created)", "Timestamp UTC+8 (Updated)"],
        [888, 309, "DEMOUSDT", "DEMO", "buy", "Spot trade", 6, 5, 30, "DEMO", "0.005", "0.03", time, time],
    )
    return [book, trades]


def _exercise(page, connection, store, calls):
    panel = page.get_by_role("region", name="Dateiimport", exact=True)
    source = panel.get_by_label("Importquelle", exact=True)
    account = panel.get_by_label("Bestehende Bitget-Verbindung", exact=True)
    upload = panel.get_by_label("Importdateien auswaehlen", exact=True)
    check = panel.get_by_role("button", name="Dateien pruefen", exact=True)
    approval = panel.get_by_role("checkbox", name="Gepruefte Dateien freigeben")
    execute = panel.get_by_role("button", name="2 Datei(en) importieren", exact=True)
    files = _documents()
    zone, scope = [
        [panel.get_by_label(f"Bitget-{field} fuer {f['name']}", exact=True) for f in files]
        for field in ("Exportzeitzone", "Produktscope")
    ]
    pair = panel.get_by_label("Bitget-Margin-Handelspaar fuer " + files[0]["name"], exact=True)
    source.select_option("bitget")
    account.select_option(connection)
    upload.set_input_files(files)
    scope[0].select_option("isolated_margin")
    expect(scope[0]).to_have_value("isolated_margin", timeout=5000)
    pair.fill("BTC_USDT")
    zone[0].fill("UTC+08:00")
    expect(pair).to_have_value("BTC_USDT")
    expect(zone[1]).to_have_value("")
    scope[0].select_option("spot")
    expect(pair).to_have_count(0)
    scope[0].select_option("isolated_margin")
    expect(pair).to_have_value("")
    source.select_option("mexc")
    source.select_option("bitget")
    expect(scope[0]).to_have_value("")
    expect(zone[0]).to_have_value("")
    expect(account).to_have_value("")
    account.select_option(connection)

    def verify():
        for offset, product in zip(zone, scope):
            offset.fill("UTC+08:00")
            product.select_option("spot")
            expect(offset).to_have_value("UTC+08:00")
        check.click()

    verify()
    expect(approval).to_be_enabled()
    expect(execute).to_be_disabled()
    approval.check()
    expect(execute).to_be_enabled()
    zone[0].fill("UTC")
    expect(approval).not_to_be_checked()
    expect(execute).to_have_count(0)
    expect(scope[0]).to_have_value("spot")
    expect(zone[1]).to_have_value("UTC+08:00")
    assert not store.list_import_batches()
    zone[0].fill("UTC+08:00")
    check.click()
    expect(execute).to_be_disabled()
    approval.check()
    execute.click()
    expect(panel).to_contain_text("Import abgeschlossen", timeout=120000)
    assert len(store.list_import_batches()) == 2
    events = store.list_canonical_events()
    assert len(events) == 3
    trade, = (e for e in events if e.event_type == "trade")
    assert (trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity) == ("DEMO", 5, "USDT", 30)
    assert (trade.fee_asset, trade.fee_quantity) == ("DEMO", Decimal("-0.005"))
    assert not any(e.quantity or e.fee_quantity for e in events if e != trade)
    page.set_viewport_size({"width": 390, "height": 844})
    panel.get_by_role("button", name="Neuer Import", exact=True).click()
    upload.set_input_files(files[::-1])
    verify()
    expect(panel.get_by_text("Bereits vorhanden", exact=True)).to_have_count(2)
    expect(panel.get_by_text("Keine neuen Buchungen.", exact=False)).to_be_visible(timeout=5000)
    expect(panel.locator('li[aria-current="step"]')).to_contain_text("Ergebnis")
    expect(approval).to_be_disabled()
    assert calls.count("execute") == 2 and calls.count("preview") == 6
    assert {e.event_id for e in events} == {e.event_id for e in store.list_canonical_events()}
    assert len(store.list_import_batches()) == 2
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def main():
    code = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(prefix="sr-bitget-wizard-") as directory, ExitStack() as stack:
        tmp = Path(directory)
        (tmp / "state").mkdir(mode=0o700)
        key = tmp / "key"
        key.write_bytes(os.urandom(32))
        key.chmod(0o600)
        config = tmp / "configs"
        config.mkdir()
        for name in ("crypto_price_sources.json", "source_registry.example.json"):
            shutil.copyfile(code / "configs" / name, config / name)
        shutil.copytree(code / "frontend/dist", tmp / "frontend/dist")
        env = {k: v for k, v in os.environ.items() if not k.startswith("STEUERREPORT_")}
        env.update({
            "STEUERREPORT_V2_ROOT": str(tmp), "STEUERREPORT_STATE_DIR": str(tmp / "state"),
            "STEUERREPORT_V2_DB": str(tmp / "synthetic.duckdb"), "STEUERREPORT_USERTRANSFER_ROOT": str(tmp / "imports"),
            "STEUERREPORT_PRIVATE_PROFILE": "", "STEUERREPORT_PRIVATE_CONFIG_DIR": str(tmp / "private"),
            "STEUERREPORT_V2_SECRET_VAULT_KEY_FILE": str(key),
        })
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        from fastapi.testclient import TestClient
        from steuerreport_v2.api.app import create_app
        from steuerreport_v2.db.duckdb_store import DuckDbStore

        store = DuckDbStore(tmp / "synthetic.duckdb")
        stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("Externer Zugriff")))
        stack.enter_context(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Externe Namensauflösung")))
        client = stack.enter_context(TestClient(create_app(store)))
        seed = client.post("/api/v1/admin/connections", json={"label": "Test", "provider": "bitget", "account": "demo"})
        assert seed.status_code == 201
        connection = seed.json()["data"]["id"]
        browser = stack.enter_context(stack.enter_context(sync_playwright()).chromium.launch(headless=True))
        page = browser.new_page(viewport={"width": 1360, "height": 940}, service_workers="block")
        errors, calls = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        origin = "http://127.0.0.1:8010"

        def handle(route):
            request = route.request
            assert request.url.startswith(origin + "/")
            path = urlsplit(request.url).path
            if request.method == "POST" and path in ("/api/v1/import/assistant/preview", "/api/v1/import/assistant/execute"):
                entry = request.post_data_json
                assert entry["connection_id"] == connection and entry["source"] == "bitget"
                assert entry["export_timezone"] == "UTC+08:00" and entry["bitget_product_scope"] == "spot"
                assert "bitget_margin_pair" not in entry
                calls.append(path.rsplit("/", 1)[1])
            else:
                assert request.method == "GET" or (request.method == "POST" and path in {
                    "/api/v1/activity/query", "/api/v1/workspace/review/query",
                })
            response = client.request(request.method, request.url[len(origin):], content=request.post_data_buffer,
                                      headers={"Content-Type": request.headers.get("content-type", "application/json")})
            route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"), body=response.content)

        page.route("**/*", handle)
        expect.set_options(timeout=15000)
        page.goto(origin + "/#import", wait_until="domcontentloaded")
        _exercise(page, connection, store, calls)
        assert not errors, errors
    print("Bitget-Import, Vorschau, Widerruf, Handelsbeine und Dublettenschutz geprüft.")


if __name__ == "__main__":
    main()
