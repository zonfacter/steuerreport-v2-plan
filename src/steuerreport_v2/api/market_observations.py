"""Explizite Portfolio-Marktpreise ohne Änderung an der Steuerdatenbank."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from steuerreport_v2.contracts.common import ApiMessage, ApiResponse
from steuerreport_v2.contracts.market_observations import MarketObservationRefresh, MarketObservationSnapshot
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.market_observations import MarketJournalFull, MarketObservationService, MarketRefreshBusy


_REASONS = {
    "market_budget_exhausted": "Das Abrufbudget ist ausgeschöpft.",
    "market_provider_unavailable": "Der Kursanbieter hat den Abruf nicht vollständig beantwortet.",
    "market_quotes_incomplete": "Für einen Teil der Positionen fehlt eine verwendbare Beobachtung.",
    "market_no_eligible_assets": "Für die ausgewählten Positionen fehlt eine belegte Anbieterzuordnung.",
    "market_run_interrupted": "Der frühere Abruf wurde unterbrochen. Der Status wurde gelesen.",
}


def build_market_observations_router(store: DuckDbStore) -> APIRouter:
    router = APIRouter(prefix="/api/v1/prices/market-observations")

    def respond(snapshot: MarketObservationSnapshot) -> ApiResponse[MarketObservationSnapshot]:
        warnings = [ApiMessage(code=snapshot.reason, message=_REASONS[snapshot.reason])] if snapshot.reason else []
        return ApiResponse(status="warning" if warnings else "ok", data=snapshot, warnings=warnings)

    def error(code: int, reason: str, message: str) -> JSONResponse:
        body = ApiResponse(status="error", errors=[ApiMessage(code=reason, message=message)])
        return JSONResponse(status_code=code, content=body.model_dump(mode="json"))

    @router.get("", response_model=ApiResponse[MarketObservationSnapshot])
    def latest_market_observations() -> ApiResponse[MarketObservationSnapshot] | JSONResponse:
        try:
            return respond(MarketObservationService(store).snapshot())
        except (OSError, ValueError):
            return error(503, "market_observations_unavailable", "Die lokale Marktpreisablage ist nicht verfügbar.")

    @router.post("/refresh", response_model=ApiResponse[MarketObservationSnapshot])
    def refresh_market_observations(payload: MarketObservationRefresh, request: Request) -> ApiResponse[MarketObservationSnapshot] | JSONResponse:
        if getattr(request.app.state, "ux_sandbox", False):
            return error(403, "connection_demo_read_only", "Die Demo erlaubt keine Anbieterabrufe.")
        try:
            return respond(MarketObservationService(store).refresh(payload))
        except MarketRefreshBusy:
            return error(409, "market_refresh_in_progress", "Ein Marktpreisabruf läuft bereits.")
        except MarketJournalFull:
            return error(429, "market_refresh_rate_limited", "Das Auftragsjournal für die letzten sieben Tage ist voll.")
        except (OSError, ValueError):
            return error(503, "market_observations_unavailable", "Die lokale Marktpreisablage ist nicht verfügbar.")

    return router
