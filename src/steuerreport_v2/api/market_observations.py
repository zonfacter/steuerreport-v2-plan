"""Explizite Portfolio-Marktpreise ohne Änderung an der Steuerdatenbank."""
from contextlib import asynccontextmanager

import duckdb
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from steuerreport_v2.contracts.common import ApiMessage, ApiResponse
from steuerreport_v2.contracts.market_observations import (
    MarketCancellation, MarketObservationHistory, MarketObservationRefresh, MarketObservationSnapshot,
    MarketScheduleStatus, MarketScheduleUpdate,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.market_journal import (
    MarketClockError, MarketJournalFull, MarketRecoveryRequired, MarketRefreshBusy, MarketRevisionConflict, MarketRunFinished,
)
from steuerreport_v2.domain.market_observations import MarketObservationService
from steuerreport_v2.domain.market_schedule import market_worker


_REASONS = {
    "market_budget_exhausted": "Das Abrufbudget ist ausgeschöpft.",
    "market_provider_unavailable": "Der Kursanbieter hat den Abruf nicht vollständig beantwortet.",
    "market_quotes_incomplete": "Für einen Teil der Positionen fehlt eine verwendbare Beobachtung.",
    "market_no_eligible_assets": "Für die ausgewählten Positionen fehlt eine belegte Anbieterzuordnung.",
    "market_run_interrupted": "Der frühere Abruf wurde unterbrochen. Der Status wurde gelesen.",
    "market_run_cancelled": "Der Marktpreisabruf wurde abgebrochen.",
    "market_clock_backwards": "Die Systemzeit liegt vor der letzten Reservierung. Bitte die Hostuhr prüfen.",
    "market_history_full": "Für neue Kursreihen fehlt Platz im Beobachtungsjournal.",
}


def build_market_observations_router(store: DuckDbStore) -> APIRouter:
    @asynccontextmanager
    async def lifespan(app):
        def tick(stopping):
            if not getattr(app.state, "ux_sandbox", False):
                MarketObservationService(store).tick(stopping)

        async with market_worker(tick):
            yield

    router = APIRouter(prefix="/api/v1/prices/market-observations", lifespan=lifespan)

    def respond(snapshot: MarketObservationSnapshot) -> ApiResponse[MarketObservationSnapshot]:
        warnings = [ApiMessage(code=snapshot.reason, message=_REASONS[snapshot.reason])] if snapshot.reason else []
        return ApiResponse(status="warning" if warnings else "ok", data=snapshot, warnings=warnings)

    def error(code: int, reason: str, message: str) -> JSONResponse:
        body = ApiResponse(status="error", errors=[ApiMessage(code=reason, message=message)])
        return JSONResponse(status_code=code, content=body.model_dump(mode="json"))

    def execute(operation, request: Request | None = None):
        if request is not None and getattr(request.app.state, "ux_sandbox", False):
            return error(403, "connection_demo_read_only", "Die Demo erlaubt keine Anbieterabrufe oder Änderungen.")
        try:
            result = operation(MarketObservationService(store))
            return respond(result) if isinstance(result, MarketObservationSnapshot) else ApiResponse(data=result)
        except MarketRefreshBusy:
            return error(409, "market_refresh_in_progress", "Ein Marktpreisabruf läuft bereits.")
        except MarketRevisionConflict:
            return error(409, "market_revision_conflict", "Der Zeitplan hat sich geändert. Bitte neu laden.")
        except MarketRecoveryRequired:
            return error(409, "market_recovery_required", "Bitte den lokalen Stand im Zeitplan erneut bestätigen.")
        except MarketClockError:
            return error(409, "market_clock_backwards", _REASONS["market_clock_backwards"])
        except MarketRunFinished:
            return error(409, "market_run_finished", "Der angegebene Abruf ist nicht mehr aktiv.")
        except MarketJournalFull:
            return error(429, "market_refresh_rate_limited", "Das Auftragsjournal für die letzten sieben Tage ist voll.")
        except (OSError, ValueError, duckdb.Error):
            return error(503, "market_observations_unavailable", "Marktpreisablage oder Bestandsdaten sind nicht verfügbar.")

    @router.get("", response_model=ApiResponse[MarketObservationSnapshot])
    def latest_market_observations() -> ApiResponse[MarketObservationSnapshot] | JSONResponse:
        return execute(lambda service: service.snapshot())

    @router.get("/history", response_model=ApiResponse[MarketObservationHistory])
    def market_observation_history(days: int = Query(30, ge=1, le=90)) -> ApiResponse[MarketObservationHistory] | JSONResponse:
        return execute(lambda service: service.history(days))

    @router.get("/schedule", response_model=ApiResponse[MarketScheduleStatus])
    def market_observation_schedule() -> ApiResponse[MarketScheduleStatus] | JSONResponse:
        return execute(lambda service: service.schedule_status())

    @router.post("/schedule", response_model=ApiResponse[MarketScheduleStatus])
    def configure_market_schedule(payload: MarketScheduleUpdate, request: Request) -> ApiResponse[MarketScheduleStatus] | JSONResponse:
        return execute(lambda service: service.configure(payload), request)

    @router.post("/refresh", response_model=ApiResponse[MarketObservationSnapshot])
    def refresh_market_observations(payload: MarketObservationRefresh, request: Request) -> ApiResponse[MarketObservationSnapshot] | JSONResponse:
        return execute(lambda service: service.refresh(payload), request)

    @router.post("/cancel", response_model=ApiResponse[MarketCancellation])
    def cancel_market_observations(payload: MarketCancellation, request: Request) -> ApiResponse[MarketCancellation] | JSONResponse:
        def cancel(service):
            service.cancel(payload.request_id)
            return payload

        return execute(cancel, request)

    return router
