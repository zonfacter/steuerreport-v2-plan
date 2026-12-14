"""Exercise a synthetic file-import-to-year-report path over a release image's HTTP API.

The caller must provide a disposable, network-isolated container with a fresh
``/state`` volume. This test never writes directly to the database and never
uses an external provider or an AI endpoint.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit


DRIVER = r'''import base64, csv as csv_module, hashlib, json, sys, urllib.error, urllib.request, zipfile
from decimal import Decimal
from io import BytesIO
from pypdf import PdfReader

BASE = "http://127.0.0.1:8010"
PHASE = sys.argv[1]
EXPECTED = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
HTTP_PATHS = []

def request(method, path, payload=None, timeout=240):
    HTTP_PATHS.append(path)
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:1000]
        raise AssertionError(f"{method} {path}: HTTP {exc.code}: {body}") from None
    with response:
        headers = {key.lower(): value for key, value in response.headers.items()}
        return response.status, headers, response.read()

def api(method, path, payload=None, timeout=240):
    status, headers, content = request(method, path, payload, timeout)
    assert status == 200, (method, path, status)
    value = json.loads(content)
    assert value.get("status") in {"ok", "warning"}, (path, value.get("errors"))
    return value["data"]

def download(path):
    status, headers, content = request("GET", path)
    assert status == 200, (path, status)
    return headers, content

def dec(value):
    return Decimal(str(value))

health = api("GET", "/api/v1/health")
assert health["database_type"] == "duckdb", health

if PHASE == "create":
    assert api("GET", "/api/v1/import/batches") == [], "Testvolume ist nicht frisch"
    assert api("GET", "/api/v1/events/canonical") == [], "Testvolume enthaelt bereits Ereignisse"
    assert api("GET", "/api/v1/tax-years/2025/reports/pdf")["artifacts"] == []

    csv = (
        "time,asset,amount,type,quote_asset,quote_quantity,account,tx_id\n"
        "2025-01-01T10:00:00Z,TEST,10,buy,EUR,100,synthetic-e2e,buy-1\n"
        "2025-02-01T10:00:00Z,TEST,-4,sell,EUR,60,synthetic-e2e,sell-1\n"
        "2025-03-01T10:00:00Z,UNPRICED,-1,sell,,,synthetic-e2e,missing-price-1\n"
    ).encode()
    input_sha256 = hashlib.sha256(csv).hexdigest()
    upload = {"source": "manual-csv", "import_mode": "file",
              "filename": "issue-9-synthetic.csv",
              "content_base64": base64.b64encode(csv).decode("ascii")}

    preview = api("POST", "/api/v1/import/assistant/preview", upload)
    assert preview["can_execute"] is True, preview
    assert preview["preview"]["row_count"] == 3
    assert api("GET", "/api/v1/import/batches") == [], "Vorschau hat Daten importiert"

    outcome = api("POST", "/api/v1/import/assistant/execute", upload, timeout=300)
    batch = outcome["batch"]
    assert batch["file_hash"] == "sha256:" + input_sha256, batch
    assert outcome["run"]["normalized_events"] == 3
    assert outcome["run"]["pipeline"]["tax_lines"] == 1

    events = api("GET", "/api/v1/events/canonical")
    assert len(events) == 3, events
    trades = {(row["tx_id"], row["asset"]): row for row in events}
    assert dec(trades[("buy-1", "TEST")]["quantity"]) == Decimal("10")
    assert dec(trades[("buy-1", "TEST")]["quote_quantity"]) == Decimal("100")
    assert trades[("buy-1", "TEST")]["quote_asset"] == "EUR"
    assert dec(trades[("sell-1", "TEST")]["quantity"]) == Decimal("-4")
    assert dec(trades[("sell-1", "TEST")]["quote_quantity"]) == Decimal("60")
    assert trades[("sell-1", "TEST")]["quote_asset"] == "EUR"

    tax_lines = api("GET", "/api/v1/tax/lines")
    valid_lines = [row for row in tax_lines if row["asset"] == "TEST"]
    assert len(valid_lines) == 1, tax_lines
    line = valid_lines[0]
    assert dec(line["quantity"]) == Decimal("4")
    assert dec(line["acquisition_cost_eur"]) == Decimal("40")
    assert dec(line["disposal_proceeds_eur"]) == Decimal("60")
    assert dec(line["gain_loss_eur"]) == Decimal("20")

    lots = [row for row in api("GET", "/api/v1/tax/lots") if row["asset"] == "TEST"]
    assert len(lots) == 1, lots
    lot = lots[0]
    assert dec(lot["quantity_total"]) == Decimal("10")
    assert dec(lot["quantity_remaining"]) == Decimal("6")
    remaining_basis = dec(lot["cost_basis_eur_total"]) * dec(lot["quantity_remaining"]) / dec(lot["quantity_total"])
    assert remaining_basis == Decimal("60"), remaining_basis

    year = api("GET", "/api/v1/tax-years/2025")
    assert dec(year["realized_gain_loss_eur"]) == Decimal("20")
    assert dec(year["taxable_disposal_proceeds_eur"]) == Decimal("60")
    assert dec(year["acquisition_cost_eur"]) == Decimal("40")
    assert year["tax_lines_count"] == 1
    assert year["missing_price_groups"] == 1 and year["unmatched_disposals"] == 1, year
    assert year["export_blocked"] is True and year["state"] == "blocked", year

    created = api("POST", "/api/v1/tax-years/2025/reports/pdf", {})
    manifest = created["manifest"]
    assert manifest["report_status"] == "preview"
    assert manifest["final_filing_allowed"] is False
    assert manifest["missing_price_groups"] == 1 and manifest["unmatched_disposals"] == 1
    assert dec(manifest["summary"]["taxable_private_disposals_eur"]) == Decimal("20")
    assert dec(manifest["summary"]["taxable_disposal_proceeds_eur"]) == Decimal("60")
    assert dec(manifest["summary"]["acquisition_cost_eur"]) == Decimal("40")
    manifest_status, _, archived_manifest_bytes = request("GET", created["manifest_endpoint"])
    assert manifest_status == 200
    archived_manifest = json.loads(archived_manifest_bytes)
    assert archived_manifest["manifest_sha256"] == manifest["manifest_sha256"]
    pdf = manifest["files"][0]
    pdf_headers, pdf_bytes = download(pdf["download_endpoint"])
    assert hashlib.sha256(pdf_bytes).hexdigest() == pdf["sha256"]
    assert len(PdfReader(BytesIO(pdf_bytes), strict=True).pages) == pdf["page_count"] <= 100
    assert pdf_headers.get("content-type", "").startswith("application/pdf")

    captured = api("POST", "/api/v1/tax-years/2025/filing-snapshots", {
        "state": "reference", "filing_kind": "original",
        "note": "synthetischer Issue-9-E2E-Test",
    }, timeout=300)
    snapshot = captured["snapshot"]
    assert snapshot["state"] == "reference" and snapshot["filing_usage_confirmed"] is False
    assert snapshot["integrity_status"] == "verified"
    snapshot_headers, package = download(snapshot["package_download_endpoint"])
    package_sha256 = hashlib.sha256(package).hexdigest()
    assert package_sha256 == snapshot["package_sha256"]
    assert snapshot_headers.get("content-type", "").startswith("application/zip")
    with zipfile.ZipFile(BytesIO(package)) as evidence_package:
        package_names = set(evidence_package.namelist())
        assert "00_Manifest/year-evidence-manifest.json" in package_names
        assert "02_Steuerliche_CSVs/tax-year-2025-filing-summary.json" in package_names
        assert "02_Steuerliche_CSVs/tax-year-2025-tax-lines.csv" in package_names
        evidence_manifest = json.loads(evidence_package.read("00_Manifest/year-evidence-manifest.json"))
        assert evidence_manifest["calculation_run_id"] == manifest["calculation_run_id"]
        assert evidence_manifest["export_ready"] is False
        summary = json.loads(evidence_package.read("02_Steuerliche_CSVs/tax-year-2025-filing-summary.json"))
        assert summary["export_ready"] is False and summary["status_label"] == "blockiert"
        assert dec(summary["taxable_private_disposals_eur"]) == Decimal("20")
        assert dec(summary["taxable_disposal_proceeds_eur"]) == Decimal("60")
        assert dec(summary["acquisition_cost_eur"]) == Decimal("40")
        tax_csv = evidence_package.read("02_Steuerliche_CSVs/tax-year-2025-tax-lines.csv").decode("utf-8-sig")
        csv_lines = list(csv_module.DictReader(tax_csv.splitlines()))
        test_line = [row for row in csv_lines if row["Asset"] == "TEST"]
        assert len(test_line) == 1
        assert dec(test_line[0]["Menge"]) == Decimal("4")
        assert dec(test_line[0]["Anschaffungskosten_EUR"]) == Decimal("40")
        assert dec(test_line[0]["Veraeusserungserloes_EUR"]) == Decimal("60")
        assert dec(test_line[0]["Gewinn_Verlust_EUR"]) == Decimal("20")
    ai_endpoint_requests = sum("/api/v1/ai/" in path for path in HTTP_PATHS)
    assert ai_endpoint_requests == 0

    result = {
        "phase": "create", "version": health["app_version"],
        "schema_version": health["schema_version"],
        "input_sha256": input_sha256,
        "file_hash": batch["file_hash"],
        "calculation_run_id": manifest["calculation_run_id"],
        "fifo_method": manifest["fifo_method"],
        "pdf_artifact_id": manifest["artifact_id"],
        "pdf_manifest_sha256": manifest["manifest_sha256"],
        "pdf_sha256": pdf["sha256"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_package_sha256": package_sha256,
        "summary": {"proceeds_eur": "60", "acquisition_cost_eur": "40",
                    "gain_eur": "20", "remaining_quantity": "6",
                    "remaining_basis_eur": "60"},
        "blocked_missing_price_and_lot": True,
        "final_filing_allowed": False,
        "ai_endpoint_requests": ai_endpoint_requests,
    }
elif PHASE == "verify":
    reports = api("GET", "/api/v1/tax-years/2025/reports/pdf")["artifacts"]
    report = next((row for row in reports if row["manifest"]["artifact_id"] == EXPECTED["pdf_artifact_id"]), None)
    assert report is not None, "Jahresbericht nach Neustart nicht archiviert"
    assert report["manifest"]["manifest_sha256"] == EXPECTED["pdf_manifest_sha256"]
    manifest_status, _, manifest_bytes = request("GET", report["manifest_endpoint"])
    assert manifest_status == 200
    manifest = json.loads(manifest_bytes)
    assert manifest["calculation_run_id"] == EXPECTED["calculation_run_id"]
    _, pdf_bytes = download(manifest["files"][0]["download_endpoint"])
    assert hashlib.sha256(pdf_bytes).hexdigest() == EXPECTED["pdf_sha256"]

    snapshots = api("GET", "/api/v1/tax-years/2025/filing-snapshots")["snapshots"]
    snapshot = next((row for row in snapshots if row["snapshot_id"] == EXPECTED["snapshot_id"]), None)
    assert snapshot is not None, "Abgabestand nach Neustart nicht vorhanden"
    assert snapshot["package_sha256"] == EXPECTED["snapshot_package_sha256"]
    _, package = download(snapshot["package_download_endpoint"])
    assert hashlib.sha256(package).hexdigest() == EXPECTED["snapshot_package_sha256"]
    events = api("GET", "/api/v1/events/canonical")
    assert len(events) == 3, "Ereignisbestand nach Neustart geaendert"
    year = api("GET", "/api/v1/tax-years/2025")
    assert dec(year["realized_gain_loss_eur"]) == Decimal("20")
    assert year["missing_price_groups"] == 1 and year["unmatched_disposals"] == 1
    ai_endpoint_requests = sum("/api/v1/ai/" in path for path in HTTP_PATHS)
    assert ai_endpoint_requests == 0
    result = {"phase": "verify", "restart_verified": True,
              "calculation_run_id": manifest["calculation_run_id"],
              "pdf_manifest_sha256": manifest["manifest_sha256"],
              "snapshot_package_sha256": snapshot["package_sha256"],
              "canonical_event_count": len(events), "year_state": year["state"],
              "ai_endpoint_requests": ai_endpoint_requests}
else:
    raise AssertionError("unknown test phase")

print(json.dumps(result, sort_keys=True))
'''


def docker(*args: str, timeout: int = 60) -> str:
    result = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode:
        label = "docker " + " ".join(args[:3])
        detail = (result.stderr or result.stdout)[-2000:]
        raise RuntimeError(f"{label} failed: {detail}")
    return result.stdout.strip()


def synthetic_target(info: dict, revision: str, version: str) -> str:
    """Refuse named user volumes, published ports and mutable image references."""
    labels = info["Config"].get("Labels") or {}
    if labels.get("org.opencontainers.image.version") != version or labels.get("org.opencontainers.image.revision") != revision:
        raise ValueError("test_container_source_labels_mismatch")
    host = info["HostConfig"]
    mounts = info["Mounts"]
    if (
        not labels.get("steuerreport.ci.synthetic")
        or host["NetworkMode"] != "none" or host.get("PortBindings")
        or not host.get("ReadonlyRootfs")
        or len(mounts) != 1 or mounts[0]["Type"] != "volume" or not mounts[0]["RW"]
        or mounts[0]["Destination"] != "/state"
        or not re.fullmatch(r"[a-f0-9]{64}", mounts[0].get("Name") or "")
        or not re.fullmatch(r"[a-f0-9]{64}", info["Id"])
    ):
        raise ValueError("require_isolated_synthetic_container")
    return info["Id"]


# Chromium stays outside Docker. Transport exactly the HTTP response from
# the running release image over docker exec, with no published test port.
READ_HTTP = r"""import base64, http.client, json, sys
conn = http.client.HTTPConnection("127.0.0.1", 8010, timeout=90)
conn.request("GET", sys.argv[1])
r = conn.getresponse()
headers = {k.lower(): v for k, v in r.getheaders()
           if k.lower() in {"content-type", "content-disposition", "content-security-policy", "location"}}
body = r.read(12 * 1024 * 1024 + 1)
assert len(body) <= 12 * 1024 * 1024
print(json.dumps([r.status, headers, base64.b64encode(body).decode("ascii")]))
"""


def browser_proof(container: str, expected: dict) -> dict:
    from playwright.sync_api import expect, sync_playwright

    fetched = set()
    errors = []

    # Chromium routes downloads outside Playwright's page interception.
    # A short-lived loopback listener covers both navigation and downloads.
    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            if (
                self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                or url.scheme or url.netloc or not self.path.startswith("/")
                or "/api/v1/ai/" in self.path
            ):
                errors.append("unexpected_browser_request")
                self.send_error(403)
                return
            try:
                status, headers, body = json.loads(
                    docker("exec", container, "python", "-c", READ_HTTP, self.path, timeout=105)
                )
                content = base64.b64decode(body, validate=True)
            except Exception:
                errors.append("container_read_failed")
                self.send_error(502)
                return
            if status >= 400 and url.path != "/favicon.ico":
                errors.append(f"{url.path} HTTP {status}")
            fetched.add(url.path)
            try:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                return

    with ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as server, sync_playwright() as pw:
        browser = pw.chromium.launch()
        origin = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page(service_workers="block", accept_downloads=True)
            page.set_default_timeout(120_000)
            page.on("pageerror", lambda _: errors.append("page_error"))

            def allow_local(route):
                if route.request.method != "GET" or not route.request.url.startswith(origin + "/"):
                    errors.append("unexpected_browser_request")
                    return route.abort()
                return route.continue_()

            page.route("**/*", allow_local)
            page.goto(origin + "/#export?tab=packages&year=2025")
            report = page.locator(".wsYearPdfItem")
            expect(report).to_have_count(1, timeout=120_000)
            expect(report).to_contain_text("Lauf " + expected["calculation_run_id"])
            expect(report).to_contain_text("Vorschau · nicht final")
            expect(report).to_contain_text("1 fehlende Preisgruppen")
            page.wait_for_load_state("networkidle")
            expect(page.get_by_role("button", name="Vorschaupaket erstellen / laden")).to_be_enabled()
            page.get_by_role("button", name="Jahres-PDF-Vorschau erzeugen").click()
            expect(page.get_by_role("button", name="Trotz Hinweisen exportieren")).to_be_enabled()
            page.get_by_role("button", name="Abbrechen", exact=True).click()
            with page.expect_download() as downloaded:
                report.get_by_role("link", name=re.compile(r"^PDF ")).first.click()
            data = downloaded.value.path().read_bytes()
            if not data.startswith(b"%PDF-") or hashlib.sha256(data).hexdigest() != expected["pdf_sha256"]:
                raise ValueError("browser_report_mismatch")
            required = {"/", "/api/v1/workspace/status", "/api/v1/export/readiness",
                        "/api/v1/tax-years/2025", "/api/v1/tax-years/2025/reports/pdf"}
            if errors or not required <= fetched or not any(
                path.startswith("/assets/") and path.endswith(".js") for path in fetched
            ):
                raise ValueError(f"browser_proof_failed: {errors}")
        finally:
            server.shutdown()
            thread.join(timeout=10)
            browser.close()
    return {"release_frontend": True, "archived_pdf_matched": True, "preview_visible": True,
            "confirmation_offered": True, "read_only": True, "distinct_http_paths": len(fetched)}


def wait_healthy(container: str) -> None:
    for _ in range(90):
        status = docker("inspect", "--format", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", container)
        if status == "running healthy":
            return
        if status.startswith(("exited", "dead")):
            raise RuntimeError("container exited during E2E run")
        time.sleep(2)
    raise TimeoutError("container health timeout after restart")


def run_driver(container: str, phase: str, expected: dict | None = None) -> dict:
    output = docker(
        "exec", container, "python", "-c", DRIVER,
        phase, json.dumps(expected or {}, separators=(",", ":")), timeout=900,
    )
    try:
        result = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError("container E2E driver returned invalid JSON") from exc
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--browser", action="store_true", help="Check the served UI and archived PDF in Chromium.")
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.container):
        raise ValueError("invalid_test_container_name")
    if not re.fullmatch(r"[0-9a-f]{40}", args.source_sha):
        raise ValueError("invalid_source_sha")

    container_info = json.loads(docker("inspect", args.container))[0]
    image_id = container_info["Image"]
    container = synthetic_target(container_info, args.source_sha, args.version)
    wait_healthy(container)
    first = run_driver(container, "create")
    if first["version"] != args.version:
        raise ValueError("test_container_application_version_mismatch")
    docker("restart", container, timeout=120)
    wait_healthy(container)
    second = run_driver(container, "verify", first)
    if second["calculation_run_id"] != first["calculation_run_id"]:
        raise ValueError("calculation_run_changed_after_restart")
    result = {
        "result": "passed",
        "test_scope": "synthetic_file_import_to_tax_report_snapshot_and_restart",
        "image_id": image_id,
        "source_sha": args.source_sha,
        "version": args.version,
        "schema_version": first["schema_version"],
        "method": first["fifo_method"],
        "input_sha256": first["input_sha256"],
        "calculation_run_id": first["calculation_run_id"],
        "report": {"artifact_id": first["pdf_artifact_id"],
                   "manifest_sha256": first["pdf_manifest_sha256"],
                   "pdf_sha256": first["pdf_sha256"]},
        "filing_snapshot": {"snapshot_id": first["snapshot_id"],
                            "package_sha256": first["snapshot_package_sha256"]},
        "synthetic_summary": first["summary"],
        "missing_price_and_lot_blocked": first["blocked_missing_price_and_lot"],
        "final_filing_allowed": first["final_filing_allowed"],
        "restart": second,
        "external_network": "disabled_by_container_network_none",
        "direct_database_writes": False,
        "ai_endpoint_requests": first["ai_endpoint_requests"] + second["ai_endpoint_requests"],
    }
    if args.browser:
        result["browser"] = browser_proof(container, first)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
