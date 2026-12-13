"""Staking-Entscheidung im normalen Transaktionspanel, mit kontrollierter API."""
from __future__ import annotations

from hashlib import sha256
import json
from urllib.parse import urlparse

from playwright.sync_api import expect

from ux_workspace_fixtures import WorkspaceFixture


def check_passive_staking(browser, base_url, output):
    fixture = WorkspaceFixture()
    staking, other = fixture.events[1:3]
    for event in (staking, other):
        event.update(event_type="staking", asset="ETH", quantity="0.05", quote_quantity="117.35")
    event_id = staking["event_id"]
    endpoint = f"/api/v1/tax/passive-staking/{event_id}"
    original = '{"type":"staking", "asset":"ETH", "quote_quantity":"117.35"}'
    preview = {
        "event_id": event_id, "event_time_utc": staking["event_time"], "year": 2025,
        "asset": "ETH", "quantity": "0.05", "gross_eur": "117.35",
        "raw_object_id": staking["raw_object_id"], "raw_sha256": sha256(original.encode()).hexdigest(),
        "input_sha256": "a" * 64, "state": "unreviewed", "decision_id": None,
    }
    initial_hash = preview["input_sha256"]
    requests, writes, external, unexpected, errors = [], [], [], [], []

    def deny(route, code):
        route.fulfill(status=409, json={"status": "error", "data": None, "errors": [{"code": code}]})

    def mock(route):
        request = route.request
        if not request.url.startswith(base_url + "/"):
            external.append(urlparse(request.url).hostname)
            route.abort()
            return
        path = urlparse(request.url).path
        if not path.startswith("/api/"):
            route.continue_()
        elif path == endpoint:
            requests.append(request.method)
            if request.method == "GET":
                fixture.send(route, preview)
                return
            writes.append(request.post_data_json)
            if preview["state"] == "unreviewed":
                preview.update(state="stale", input_sha256="b" * 64, decision_id="old-review")
                deny(route, "passive_staking_inputs_changed")
                return
            preview.update(
                state="revoked" if request.post_data_json["action"] == "revoke" else "confirmed",
                decision_id="current-review",
            )
            fixture.send(route, preview)
        elif path.startswith("/api/v1/tax/passive-staking/"):
            deny(route, "passive_staking_evidence_incomplete")
        elif path.endswith("/tax-valuation-evidence"):
            fixture.send(route, {"schema_version": "tax-valuation-evidence-v1",
                                 "event_id": path.split("/")[-2], "status": "not_recorded"})
        elif path.startswith("/api/v1/activity/events/"):
            event = next(row for row in fixture.events if path.endswith("/" + row["event_id"]))
            fixture.send(route, {
                "event": event,
                "raw": {"payload_json": original, "raw_object_id": event["raw_object_id"],
                        "row_number": 2, "filename": "synthetic-staking.csv", "batch_id": "test-batch"},
                "ledger": [], "tax_lines": [], "corrections": [], "decisions": [],
                "ledger_count": 0, "tax_lines_count": 0, "details_limit": 200,
            })
        elif request.method == "GET" or path == "/api/v1/activity/query":
            if not fixture.handle(route):
                fixture.send(route, {})
        else:
            unexpected.append(path)
            route.abort()

    context = browser.new_context(viewport={"width": 390, "height": 844})
    context.route("**/*", mock)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(type(error).__name__))

    def open_event(identifier):
        table = page.get_by_role("region", name="Transaktionstabelle, horizontal scrollbar")
        table.get_by_role("button", name=f"Details zu Ereignis {identifier}", exact=True).click()
        dialog = page.get_by_role("dialog", name="Transaktionsdetails", exact=True)
        expect(dialog.get_by_text("Ereignis-ID", exact=True)).to_be_visible()
        dialog.get_by_role("tab", name="Steuerzuordnung", exact=True).click()
        return dialog.get_by_role("region", name="Passives Staking prüfen", exact=True)

    try:
        page.goto(base_url + "/#flows?tab=transactions&type=staking", wait_until="domcontentloaded")
        assert not requests
        panel = open_event(event_id)
        expect(panel.get_by_text("117,35 EUR", exact=True)).to_be_visible()
        expect(panel.get_by_text("Noch nicht bestätigt", exact=True)).to_be_visible()
        assert requests and set(requests) == {"GET"}
        panel.get_by_text("Originalzeile und Prüfsummen", exact=True).click()
        expect(panel.get_by_text(original, exact=True)).to_be_visible()
        expect(panel.get_by_text(initial_hash, exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(output / "staking-original-390.png"), animations="disabled")
        submit = panel.get_by_role("button", name="Staking-Zufluss bestätigen", exact=True)
        expect(submit).to_be_disabled()
        rationale = "Geprüfte Originalzeile und belegter EUR-Zufluss."
        panel.get_by_label("Begründung", exact=True).fill(rationale)
        expect(submit).to_be_disabled()
        panel.get_by_role("checkbox").check()
        expect(submit).to_be_enabled()
        assert not writes
        submit.click()
        expect(panel.get_by_text("Die Grundlage hat sich geändert.", exact=False)).to_be_visible()
        expect(panel.get_by_text("Bisherige Bestätigung veraltet.", exact=False)).to_be_visible()
        expect(submit).to_be_disabled()
        assert writes == [{"action": "confirm", "input_sha256": initial_hash, "rationale": rationale}]
        panel.get_by_label("Begründung", exact=True).fill(rationale)
        panel.get_by_role("checkbox").check()
        submit.click()
        expect(panel.get_by_text("Bestätigter Bruttozufluss", exact=True)).to_be_visible()
        assert writes[-1] == {"action": "confirm", "input_sha256": "b" * 64, "rationale": rationale}

        revoke = panel.get_by_role("button", name="Bestätigung zurückziehen", exact=True)
        expect(revoke).to_be_disabled()
        panel.get_by_label("Begründung", exact=True).fill("Abweichende steuerliche Zuordnung festgestellt.")
        panel.get_by_role("checkbox").check()
        revoke.click()
        expect(panel.get_by_text("Bestätigung zurückgezogen", exact=True)).to_be_visible()
        assert [row["action"] for row in writes] == ["confirm", "confirm", "revoke"]
        page.get_by_role("button", name="Details schließen", exact=True).click()

        preview["raw_sha256"] = "0" * 64
        panel = open_event(event_id)
        expect(panel.get_by_text("Die angezeigte Originalzeile passt nicht zur Eingabebindung.", exact=True)).to_be_visible()
        expect(panel.get_by_role("button", name="Staking-Zufluss bestätigen", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Details schließen", exact=True).click()
        panel = open_event(other["event_id"])
        expect(panel.get_by_text("Eine Bestätigung setzt die Originalzeile", exact=False)).to_be_visible()
        expect(panel.get_by_role("button", name="Staking-Zufluss bestätigen", exact=True)).to_have_count(0)
        assert len(writes) == 3 and not external and not unexpected and not errors
    finally:
        context.close()

    result = {"original_hash_checked": True, "separate_opt_in": True, "stale_rejected": True,
              "ineligible_blocked": True, "revocation_confirmed": True, "real_external_requests": 0}
    (output / "passive-staking-browser.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
