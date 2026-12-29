"""Exercise the local receipt display with synthetic records and no remote calls."""
from hashlib import sha256
from urllib.parse import urlparse

from playwright.sync_api import expect

from ux_workspace_fixtures import WorkspaceFixture


def check_cryptocom_receipts(browser, base_url):
    fixture = WorkspaceFixture()
    fixture.events = fixture.events[:7]
    mirror, replaced, ordinary, nonzero, fee, swap, imported = fixture.events
    proof = sha256(b"synthetic transaction").hexdigest()
    prefix = "crypto-com-erc20-btc-v1:"
    for event in fixture.events:
        event.update(event_type="unknown", source="binance", asset="BTC", quantity="0E-18",
                     source_ref=prefix + "mirror:" + proof, tx_id=None, fee_asset=None,
                     fee_quantity=None, quote_asset=None, quote_quantity=None)
    replaced.update(source="manual-csv", source_ref=prefix + "superseded:" + proof)
    ordinary.update(source_ref=prefix + "mirror:incomplete")
    nonzero.update(quantity="0.000000000000000001")
    fee.update(source="pionex", event_type="transfer", asset="MXC", quantity="-75",
               fee_asset="MXC", fee_quantity="2", source_ref="demo-fee")
    swap.update(source="crypto_com_receipts", event_type="trade", quantity="0.05",
                quote_asset="MXC", quote_quantity="70", source_ref="demo-trade")
    imported.update(source="demo", event_type="trade", quantity="0.1", source_ref="demo-preview")
    by_id = {row["event_id"]: row for row in fixture.events}
    rate = sha256(b"synthetic price").hexdigest()
    fx = sha256(b"synthetic fx").hexdigest()

    def evidence(event):
        event_id = event["event_id"]
        stamp = event["event_time"]
        base = dict(role="fee", allocation="transfer_service", source_event_id=event_id,
                    method="historical_price", asset="MXC", quantity="2", amount_eur="2",
                    price_id="receipt:" + proof, price_source="crypto.com:exchange:MXC_USD:1m_close:ecb",
                    price_origin="import_snapshot", price_original_currency="USD",
                    price_original_value="1.25", fx_source="ECB", fx_date=stamp[:10],
                    fx_rate_to_eur="0.8", unit_price_eur="1", valuation_at=stamp, price_reference_at=stamp,
                    price_observed_at=stamp, import_preview_id=None, source_sha256=[rate, fx])
        if event is imported:
            base.update(role="trade_buy", allocation=None, price_id="demo", price_source="demo",
                        import_preview_id="synthetic-preview", source_sha256=[rate])
        if event is swap:
            base.update(role="swap", allocation=None, swap_effect="acquisition_cost",
                        swap_price_basis="given", quantity="70", amount_eur="70")
        return {"schema_version": "tax-valuation-evidence-v1", "event_id": event_id,
                "status": "recorded", "recorded_at": stamp, "run_id": "demo", "entries": [base]}

    unexpected = []

    def mock(route):
        req = route.request
        path = urlparse(req.url).path
        if not req.url.startswith(base_url + "/") or (req.method != "GET" and path != "/api/v1/activity/query"):
            unexpected.append(req.method)
            route.abort()
        elif not path.startswith("/api/"):
            route.continue_()
        elif path.startswith("/api/v1/activity/events/"):
            event = by_id[path.split("/")[5]]
            if path.endswith("/tax-valuation-evidence"):
                fixture.send(route, evidence(event))
            else:
                fixture.send(route, {"event": event, "raw": None, "ledger": [], "tax_lines": [],
                                     "decisions": [], "corrections": [], "ledger_count": 0,
                                     "tax_lines_count": 0, "details_limit": 200})
        elif not fixture.handle(route):
            fixture.send(route, {})

    for width in (390, 1366):
        context = browser.new_context(viewport={"width": width, "height": 850})
        try:
            context.route("**/*", mock)
            page = context.new_page()
            page.on("pageerror", lambda error: unexpected.append(type(error).__name__))
            page.goto(base_url + "/#flows?tab=transactions", wait_until="domcontentloaded")
            table = page.get_by_role("region", name="Transaktionstabelle, horizontal scrollbar")
            expect(table.get_by_text("Kontoauszug abgeglichen", exact=True)).to_have_count(1)
            expect(table.get_by_text("Ersatzlos abgelöst", exact=True)).to_have_count(1)
            expect(table.get_by_text("Unbekannter Typ", exact=True)).to_have_count(2)
            for event in (mirror, replaced, fee, swap, imported):
                button = "Details zu Ereignis " + event["event_id"]
                table.get_by_role("button", name=button, exact=True).click()
                dialog = page.get_by_role("dialog", name="Transaktionsdetails", exact=True)
                if event is mirror or event is replaced:
                    expect(dialog.get_by_text("Die Binance-Gutschrift zählt einmal.", exact=False)).to_be_visible()
                else:
                    dialog.get_by_role("tab", name="Steuerzuordnung", exact=True).click()
                    region = dialog.get_by_role("region", name="Historischer EUR-Kursnachweis", exact=True)
                    expect(region.get_by_text(rate, exact=True)).to_be_visible()
                    if event is imported:
                        link = region.get_by_role("link", name="Originalbeleg 1 öffnen")
                        assert link.get_attribute("href").endswith("/synthetic-preview/evidence/" + rate)
                    else:
                        expect(region.get_by_text(fx, exact=True)).to_be_visible()
                        expect(region.get_by_text("Kursnachweise (SHA-256)", exact=True)).to_be_visible()
                        expect(region.get_by_role("link")).to_have_count(0)
                        if event is fee:
                            expect(region).to_contain_text("Auszahlungsgebühr in Kryptowerten")
                            expect(region).not_to_contain_text("transfer_service")
                        else:
                            expect(region).to_contain_text("Marktkurs des abgegebenen Tokens")
                dialog.get_by_role("button", name="Details schließen", exact=True).click()
                expect(dialog).to_have_count(0)
        finally:
            context.close()
    assert not unexpected, unexpected
    return {"receipt_display": True, "unknown_preserved": True, "preview_link": True}
