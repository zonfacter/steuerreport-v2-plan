"""Expliziter Portfolio-Marktpreisabruf mit eigener privater Ablage."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import time
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, Field

from steuerreport_v2.contracts.market_observations import (
    MarketObservation, MarketObservationRefresh, MarketObservationSnapshot, MarketReason, MarketStatus,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex
from steuerreport_v2.domain.external_http import managed_client, outbound_scope
from steuerreport_v2.domain.external_price_backfill import (
    DEFAULT_CONFIG, DEFILLAMA_COINS_BASE_URL, FRANKFURTER_BASE_URL,
    ExternalPriceBackfillService, checked_eur_price,
)
from steuerreport_v2.domain.historical_fx import select_fx_reference
from steuerreport_v2.domain.request_limits import RequestLimitError
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder
from steuerreport_v2.paths import PROJECT_ROOT
from steuerreport_v2.private_settings import private_state_root


MAX_OBSERVATIONS = 4096
MAX_JOURNAL_RUNS = 256
MAX_DAILY_REQUESTS = 60
MAX_ASSETS = 100
MAX_STATE_BYTES = 4 * 1024 * 1024
QUOTE_AGE = timedelta(days=3)
PROVIDER_ID = re.compile(
    r"(?:coingecko:[a-z0-9][a-z0-9_-]{0,99}|solana:[1-9A-HJ-NP-Za-km-z]{32,44}|ethereum:0x[0-9a-f]{40})"
)


class MarketRefreshBusy(RuntimeError):
    pass


class MarketJournalFull(RuntimeError):
    pass


class _Run(BaseModel):
    request_id: UUID
    started_at: AwareDatetime
    attempted_requests: int = Field(default=0, ge=0, le=12)
    skipped_assets: list[str] = Field(default_factory=list, max_length=MAX_ASSETS)
    status: MarketStatus = "running"
    reason: MarketReason | None = None


class _State(BaseModel):
    observations: list[MarketObservation] = Field(default_factory=list, max_length=MAX_OBSERVATIONS)
    runs: list[_Run] = Field(default_factory=list, max_length=MAX_JOURNAL_RUNS)
    budget_day: date | None = None
    requests_today: int = Field(default=0, ge=0, le=MAX_DAILY_REQUESTS)


def _read_state(path: Path) -> _State:
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError("market_state_path_invalid")
    try:
        with path.open("rb") as file:
            data = file.read(MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return _State()
    if len(data) > MAX_STATE_BYTES:
        raise ValueError("market_state_too_large")
    return _State.model_validate_json(data)


def _write_state(path: Path, state: _State) -> None:
    content = state.model_dump_json().encode()
    if len(content) > MAX_STATE_BYTES:
        raise ValueError("market_state_too_large")
    descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _refresh_lock(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError("market_state_path_invalid")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MarketRefreshBusy("market_refresh_in_progress") from None
        yield
    finally:
        os.close(descriptor)


def _refresh_active(path: Path) -> bool:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(descriptor)


def _provider_payload(client: httpx.Client, url: str, *, params=None) -> object:
    response = client.get(url, params=params, headers={"accept": "application/json"})
    response.raise_for_status()
    return json.loads(response.content, parse_float=Decimal)


def _market_quotes(client: httpx.Client, plan: dict[str, str], clock) -> tuple[dict[str, tuple[Decimal, datetime]], datetime]:
    ids = ",".join(sorted(set(plan.values())))
    document = _provider_payload(client, f"{DEFILLAMA_COINS_BASE_URL}/prices/current/{ids}")
    now = clock()
    coins = document.get("coins") if isinstance(document, dict) else None
    if not isinstance(coins, dict):
        return {}, now
    quotes: dict[str, tuple[Decimal, datetime]] = {}
    for asset, provider_id in plan.items():
        row = coins.get(provider_id)
        timestamp = row.get("timestamp") if isinstance(row, dict) else None
        price = row.get("price") if isinstance(row, dict) else None
        if type(timestamp) is not int or type(price) not in {int, Decimal}:
            continue
        try:
            observed = datetime.fromtimestamp(timestamp, UTC)
        except (OverflowError, OSError, ValueError):
            continue
        value = Decimal(price)
        if now - QUOTE_AGE <= observed <= now and value.is_finite() and value > 0:
            quotes[asset] = value, observed
    return quotes, now


def _collect(client: httpx.Client, plan: dict[str, str], clock) -> list[MarketObservation]:
    quotes, fetched_at = _market_quotes(client, plan, clock)
    if not quotes:
        return []
    days = [stamp.date() for _, stamp in quotes.values()]
    # Fetch actual dated observations. A closure/weekend is represented by
    # an earlier source day, never by carrying a quote forward as a new one.
    start = min(days) - timedelta(days=7)
    end = max(days)
    document = _provider_payload(client, f"{FRANKFURTER_BASE_URL}/{start}..{end}",
                                 params={"from": "USD", "to": "EUR"})
    rates = document.get("rates") if isinstance(document, dict) and document.get("base") == "USD" and document.get("amount") == 1 else None
    if not isinstance(rates, dict):
        return []
    observations = [
        {"date": day, "base": "USD", "quote": "EUR", "rate": value["EUR"], "source": "frankfurter"}
        for day, value in rates.items() if isinstance(value, dict) and "EUR" in value
    ]
    result = []
    for asset, (usd, stamp) in quotes.items():
        fx = select_fx_reference(observations, stamp.date())
        price = checked_eur_price(usd, fx.rate_eur_per_usd) if fx else None
        if fx is not None and price is not None:
            result.append(MarketObservation(
                asset=asset, provider_id=plan[asset], price_usd=usd, price_eur=price,
                observed_at=stamp, fetched_at=fetched_at, fx_date=fx.reference_date, usd_eur=fx.rate_eur_per_usd,
            ))
    return result


class MarketObservationService:
    def __init__(self, store: DuckDbStore, *, clock=lambda: datetime.now(UTC)) -> None:
        self.store = store
        self.clock = clock
        self.directory = private_state_root() / "market-observations"
        if self.directory.resolve().is_relative_to(PROJECT_ROOT.resolve()):
            raise ValueError("market_state_path_invalid")
        self.path = self.directory / "state.json"
        self.lock_path = self.directory / "refresh.lock"
        self.prices = ExternalPriceBackfillService(store)

    def _plan(self, requested: list[str], connection, *, limit=MAX_ASSETS) -> tuple[dict[str, str], list[str]]:
        positions = {
            entry.asset.upper() for entry in BalanceLedgerBuilder(self.store).positions()
            if entry.quantity > 0 and entry.asset.upper() != "EUR"
        }
        selected = sorted(positions & set(requested) if requested else positions)[:limit]
        identities = AssetIdentityIndex(self.store, connection=connection)
        aliases = self.prices._alias_map(self.prices._load_assets(str(DEFAULT_CONFIG)))
        choices = self.prices._current_asset_plan(
            aliases, selected, self.prices._token_risk_statuses(), connection=connection, identity_index=identities,
        )
        plan = {}
        for asset, (configured, reason) in choices.items():
            if reason or not configured:
                continue
            provider_id = configured.defillama_id
            if not provider_id and configured.coingecko_id:
                provider_id = f"coingecko:{configured.coingecko_id}"
            if not provider_id or not PROVIDER_ID.fullmatch(provider_id):
                continue
            # Symbols without a contract are eligible through bundled native listings.
            # Contract IDs require the original recorded network+contract.
            identity = identities.identities.get(asset)
            if identity is not None:
                if provider_id != identity.provider_id:
                    continue
            elif not provider_id.startswith("coingecko:") or configured.operator_mapping is not None:
                continue
            plan[asset] = provider_id
        return plan, sorted(set(requested or selected) - plan.keys())

    def _snapshot(self, state: _State, run: _Run | None) -> MarketObservationSnapshot:
        latest = {}
        if state.observations:
            observed_assets = sorted({item.asset for item in state.observations})
            with self.store.connect() as connection:
                plan, _ = self._plan(observed_assets, connection, limit=MAX_OBSERVATIONS)
            for item in state.observations:
                current = latest.get(item.asset)
                if plan.get(item.asset) == item.provider_id and item.observed_at <= self.clock() and (
                    current is None or item.observed_at > current.observed_at
                ):
                    latest[item.asset] = item
        values = [latest[symbol] for symbol in sorted(latest)]
        if run is None:
            return MarketObservationSnapshot(observations=values)
        state_status, reason = run.status, run.reason
        if state_status == "running" and not _refresh_active(self.lock_path):
            state_status, reason = "interrupted", "market_run_interrupted"
        return MarketObservationSnapshot(observations=values, request_id=run.request_id, status=state_status,
                                         reason=reason, attempted_requests=run.attempted_requests,
                                         skipped_assets=run.skipped_assets)

    def snapshot(self) -> MarketObservationSnapshot:
        state = _read_state(self.path)
        return self._snapshot(state, state.runs[-1] if state.runs else None)

    def refresh(self, request: MarketObservationRefresh) -> MarketObservationSnapshot:
        with _refresh_lock(self.lock_path):
            state = _read_state(self.path)
            now = self.clock()
            # An interrupted worker keeps its deducted attempts. Replaying a
            # retained ID returns the previous outcome and never repeats I/O.
            for run in state.runs:
                if run.status == "running":
                    run.status, run.reason = "interrupted", "market_run_interrupted"
            for run in state.runs:
                if run.request_id == request.request_id:
                    return self._snapshot(state, run)
            state.runs = [run for run in state.runs if run.started_at >= now - timedelta(days=7)]
            if len(state.runs) == MAX_JOURNAL_RUNS:
                raise MarketJournalFull("market_refresh_rate_limited")
            run = _Run(request_id=request.request_id, started_at=now)
            state.runs.append(run)
            _write_state(self.path, state)
            return self._refresh(request, state, run)

    def _refresh(self, request: MarketObservationRefresh, state: _State, run: _Run) -> MarketObservationSnapshot:
        assets = [asset.upper() for asset in request.assets]
        with self.store.connect() as connection:
            plan, skipped = self._plan(assets, connection)
        found: list[MarketObservation] = []
        reason: MarketReason | None = None

        def reserve() -> None:
            day = self.clock().date()
            if state.budget_day is None or day > state.budget_day:
                state.budget_day, state.requests_today = day, 0
            if state.requests_today >= MAX_DAILY_REQUESTS:
                raise RequestLimitError("market_daily_budget_exhausted")
            state.requests_today += 1
            run.attempted_requests += 1
            _write_state(self.path, state)

        if not plan:
            reason = "market_no_eligible_assets"
        else:
            symbols = list(plan)
            with outbound_scope(deadline=time.time() + 30, max_requests=request.max_requests, reserve_request=reserve):
                with managed_client(timeout=8, max_response_bytes=512 * 1024) as client:
                    for offset in range(0, len(symbols), 25):
                        batch = {asset: plan[asset] for asset in symbols[offset:offset + 25]}
                        try:
                            found.extend(_collect(client, batch, self.clock))
                        except RequestLimitError as exc:
                            reason = ("market_budget_exhausted" if str(exc) in {
                                "request_budget_exhausted", "market_daily_budget_exhausted",
                            } else "market_provider_unavailable")
                            break
                        except (httpx.HTTPError, ValueError):
                            reason = "market_provider_unavailable"
                            break

        with self.store.connect() as connection:
            current, _ = self._plan(assets, connection)
            accepted = [item for item in found if current.get(item.asset) == item.provider_id]
            cached = {(item.asset, item.provider_id, item.observed_at.date()): item
                      for item in state.observations if item.observed_at >= self.clock() - timedelta(days=90)}
            for item in accepted:
                key = item.asset, item.provider_id, item.observed_at.date()
                if key not in cached or item.observed_at > cached[key].observed_at:
                    cached[key] = item
            state.observations = sorted(cached.values(), key=lambda item: item.observed_at)[-MAX_OBSERVATIONS:]
            run.skipped_assets = sorted(set(skipped) | (plan.keys() - {item.asset for item in accepted}))[:MAX_ASSETS]
            run.reason = reason or ("market_quotes_incomplete" if run.skipped_assets else None)
            run.status = "partial" if run.reason else "complete"
            _write_state(self.path, state)
        return self._snapshot(state, run)
