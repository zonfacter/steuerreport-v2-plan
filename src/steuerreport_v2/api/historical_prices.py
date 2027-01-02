"""Versionierter, geheimnisfreier Preisworkflow; keine Fachlogik im Router."""
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from steuerreport_v2.contracts.common import ApiMessage, ApiResponse
from steuerreport_v2.contracts.price_admissions import (
    PriceAdmissionApply, PriceAdmissionDraftRequest, PriceAdmissionReport, PriceAdmissionRevoke,
)
from steuerreport_v2.contracts.price_evidence import EvidenceDatetime
from steuerreport_v2.contracts.price_import_evidence import PriceImportEvidenceReport
from steuerreport_v2.contracts.prices import V1FxCacheHistoricalPreviewRequest
from steuerreport_v2.contracts.historical_prices import (
    HistoricalPriceApply,
    HistoricalPriceContinue,
    HistoricalPriceFetch,
    HistoricalPriceQuery,
    HistoricalPricePreviewApplicabilityItem,
    HistoricalPricePreviewListItem,
    ManualHistoricalPricePreviewRequest,
    PriceMapping,
)
from steuerreport_v2.domain.historical_prices import HistoricalPriceError, HistoricalPriceService
from steuerreport_v2.domain.import_paths import ImportPathError, import_path
from steuerreport_v2.domain.price_import_evidence import PriceImportEvidenceService
from steuerreport_v2.domain.price_admissions import PriceAdmissionError, PriceAdmissionService


class _PriceRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe(request: Request):
            def error(code, status):
                return JSONResponse(status_code=status, content={"status": "error", "errors": [{"code": code, "message": code}], "data": None})
            read_only = request.method == "GET" or request.url.path.endswith("/plan")
            if not read_only and getattr(request.app.state, "ux_sandbox", False) is True:
                return error("historical_price_demo_read_only", 403)
            try:
                return await handler(request)
            except ImportPathError:
                return error("import_path_not_allowed", 400)
            except RequestValidationError:
                return error("historical_price_request_invalid", 422)
            except HistoricalPriceError as exc:
                return error(exc.public_code, 404 if exc.public_code.endswith("not_found") else 409)
            except PriceAdmissionError as exc:
                return error(exc.code, exc.http_status)
            except Exception:
                return error("historical_price_service_unavailable", 503)
        return safe


def build_historical_prices_router(store, on_apply):
    router = APIRouter(prefix="/api/v1/prices/historical", tags=["Prices"], route_class=_PriceRoute)
    service = HistoricalPriceService(store)
    admissions = PriceAdmissionService(store)

    @router.post("/plan")
    def plan(request: HistoricalPriceQuery) -> ApiResponse[dict]:
        return ApiResponse(data=service.plan(request))

    @router.get("/mappings")
    def mappings() -> ApiResponse[dict]:
        return ApiResponse(data=service.mappings())

    @router.put("/mappings")
    def save_mapping(request: PriceMapping) -> ApiResponse[dict]:
        return ApiResponse(data=service.save_mapping(request))

    @router.get("/previews")
    def recent(include_applicability: bool = False) -> ApiResponse[list[HistoricalPricePreviewApplicabilityItem | HistoricalPricePreviewListItem]]:
        items = service.recent(include_applicability=True) if include_applicability else service.recent()
        partial = any(item["integrity_status"] == "unavailable" for item in items)
        return ApiResponse(data=items, status="warning" if partial else "ok", warnings=[ApiMessage(
            code="historical_price_recent_partial",
            message="Einige gespeicherte Preisvorschauen sind nicht unverändert prüfbar; sie bleiben sichtbar.",
        )] if partial else [])

    @router.get("/previews/{request_id}")
    def get(request_id: UUID, include_applicability: bool = False) -> ApiResponse[dict]:
        return ApiResponse(data=service.details(request_id) if include_applicability else service.get(request_id))

    @router.get("/previews/{request_id}/status")
    def status(request_id: UUID) -> ApiResponse[dict]:
        return ApiResponse(data=service.status(request_id))

    @router.get("/previews/{request_id}/prices/{price_id}/evidence")
    def price_evidence(request_id: UUID, price_id: UUID) -> ApiResponse[PriceImportEvidenceReport]:
        return ApiResponse(data=PriceImportEvidenceService(store).read(request_id, price_id))

    @router.get("/previews/{request_id}/prices/{price_id}/evidence/{sha}")
    def price_original(request_id: UUID, price_id: UUID, sha: str) -> Response:
        content, filename = PriceImportEvidenceService(store).download(request_id, price_id, sha)
        return Response(content=content, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        })

    @router.post("/previews/{request_id}/prices/{price_id}/admission-previews")
    def prepare_admission(request_id: UUID, price_id: UUID, request: PriceAdmissionDraftRequest) -> ApiResponse[PriceAdmissionReport]:
        return ApiResponse(data=admissions.prepare(request_id, price_id, request))

    @router.get("/previews/{request_id}/prices/{price_id}/admission-previews/{draft_id}")
    def get_admission_preview(request_id: UUID, price_id: UUID, draft_id: UUID) -> ApiResponse[PriceAdmissionReport]:
        return ApiResponse(data=admissions.get(request_id, price_id, draft_id))

    @router.post("/previews/{request_id}/prices/{price_id}/admission-previews/{draft_id}/apply")
    def apply_admission(request_id: UUID, price_id: UUID, draft_id: UUID,
                        request: PriceAdmissionApply) -> ApiResponse[PriceAdmissionReport]:
        result = admissions.apply(request_id, price_id, draft_id, request)
        on_apply()
        return ApiResponse(data=result)

    @router.get("/previews/{request_id}/prices/{price_id}/admissions")
    def get_admission(request_id: UUID, price_id: UUID,
                      valuation_at: EvidenceDatetime) -> ApiResponse[PriceAdmissionReport | None]:
        return ApiResponse(data=admissions.read_admission(request_id, price_id, valuation_at))

    @router.post("/previews/{request_id}/prices/{price_id}/admissions/{draft_id}/revoke")
    def revoke_admission(request_id: UUID, price_id: UUID, draft_id: UUID,
                         request: PriceAdmissionRevoke) -> ApiResponse[PriceAdmissionReport]:
        result = admissions.revoke(request_id, price_id, draft_id, request)
        on_apply()
        return ApiResponse(data=result)

    @router.get("/previews/{request_id}/prices/{price_id}/admission-previews/{draft_id}/method-original")
    def admission_method_original(request_id: UUID, price_id: UUID, draft_id: UUID) -> Response:
        content, filename = admissions.method_original(request_id, price_id, draft_id)
        return Response(content=content, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        })

    @router.post("/previews/{request_id}/continue")
    def continue_preview(request_id: UUID, request: HistoricalPriceContinue) -> ApiResponse[dict]:
        return ApiResponse(data=service.continue_preview(request_id, request))

    @router.get("/previews/{request_id}/report.json")
    def json_report(request_id: UUID) -> Response:
        from steuerreport_v2.domain.historical_price_reports import report_json
        from steuerreport_v2.importers.source_history_importer import canonical_json
        return Response(content=canonical_json(report_json(service.get(request_id))), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="historical-prices-{request_id}.json"'})

    @router.get("/previews/{request_id}/report.md")
    def markdown_report(request_id: UUID) -> Response:
        from steuerreport_v2.domain.historical_price_reports import report_markdown
        return Response(content=report_markdown(service.get(request_id)), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="historical-prices-{request_id}.md"'})

    @router.get("/previews/{request_id}/report.zip")
    def zip_report(request_id: UUID) -> Response:
        from steuerreport_v2.domain.historical_price_reports import report_zip
        try:
            preview = service.get(request_id)
            allowed = {item["sha256"] for item in preview["evidence"]}
            def original(sha):
                if sha not in allowed:
                    raise ValueError("historical_price_not_found")
                return service._path("evidence", sha + ".body").read_bytes()
            content = report_zip(preview, original)
        except ValueError:
            raise HistoricalPriceError("historical_price_report_invalid_or_too_large") from None
        return Response(content=content, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="historical-prices-{request_id}.zip"'})

    @router.get("/previews/{request_id}/evidence/{sha}")
    def evidence(request_id: UUID, sha: str) -> Response:
        preview = service.get(request_id)
        item = next((value for value in preview["evidence"] if value["sha256"] == sha), None)
        if item is None:
            raise HistoricalPriceError("historical_price_not_found")
        content = service.evidence(request_id, sha)
        if str(item.get("kind", "")).startswith("manual_"):
            filename = quote(item["filename"], safe="")
            return Response(content=content, media_type=item.get("media_type") or "application/octet-stream", headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            })
        return Response(content=content, media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="historical-price-{sha}.json"',
        })

    @router.post("/previews")
    def fetch(request: HistoricalPriceFetch) -> ApiResponse[dict]:
        return ApiResponse(data=service.fetch(request))

    @router.post("/manual-previews")
    def manual_preview(request: ManualHistoricalPricePreviewRequest) -> ApiResponse[dict]:
        """Speichert manuelle EUR-/FX-Belege und berechnet eine isolierte Vorschau ohne Anbieterabruf."""
        return ApiResponse(data=service.manual_preview(request))

    @router.post("/v1-fx-previews")
    def v1_fx_preview(request: V1FxCacheHistoricalPreviewRequest) -> ApiResponse[dict]:
        """Bindet gepruefte V1-Originale an eine isolierte historische Preisvorschau."""
        return ApiResponse(data=service.v1_fx_preview(request.model_copy(update={"db_path": import_path(request.db_path)})))

    @router.post("/previews/{request_id}/apply")
    def apply(request_id: UUID, request: HistoricalPriceApply) -> ApiResponse[dict]:
        result = service.apply(request_id, request)
        on_apply()
        return ApiResponse(data=result)

    return router
