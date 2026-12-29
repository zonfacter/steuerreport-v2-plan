"""Expliziter Portfolio-Marktpreisabruf mit eigener privater Ablage."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import re
from threading import Event
import time
from uuid import UUID, uuid4

import httpx

from steuerreport_v2.contracts.market_observations import (
    MarketExchangeGap, MarketExchangeProduct, MarketObservation, MarketObservationHistory, MarketObservationRefresh, MarketObservationSnapshot,
    MarketProvider, MarketReason, MarketRunStatus, MarketScheduleStatus, MarketScheduleUpdate, MarketSkipReason, MarketTrigger,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex, NATIVE_PRICE_IDENTITIES
from steuerreport_v2.domain.market_solana_evidence import archived_market_identity
from steuerreport_v2.domain.market_exchange_products import RULE_VERSION
from steuerreport_v2.domain.external_http import managed_client, outbound_scope
from steuerreport_v2.domain.external_price_backfill import (
    COINGECKO_BASE_URL, DEFAULT_CONFIG, DEFILLAMA_COINS_BASE_URL, FRANKFURTER_BASE_URL,
    ExternalPriceBackfillService, checked_eur_price,
)
from steuerreport_v2.domain.historical_fx import select_fx_reference
from steuerreport_v2.domain.market_journal import (
    MAX_ASSETS, MAX_DAILY_REQUESTS, MAX_OBSERVATIONS,
    MarketCancellationSignal, MarketClockError, MarketJournal, MarketRecoveryRequired,
    MarketRefreshBusy, MarketRevisionConflict, MarketRun, MarketState, _refresh_lock,
)
from steuerreport_v2.domain.request_limits import RequestCancelled, RequestLimitError
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


QUOTE_AGE = timedelta(days=3)
PROVIDER_ID = re.compile(
    r"(?:coingecko:[a-z0-9][a-z0-9_-]{0,99}|solana:[1-9A-HJ-NP-Za-km-z]{32,44}|ethereum:0x[0-9a-f]{40})"
)


@dataclass(frozen=True)
class _Instrument:
    defillama_id: str
    native_id: str | None
    original: bool

    def key(self, provider: MarketProvider, trigger: MarketTrigger) -> str | None:
        if provider == "coingecko":
            return self.native_id
        if trigger == "daily" and not self.original:
            return None
        return self.defillama_id


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_market_key")
        result[key] = value
    return result


def _provider_payload(client: httpx.Client, url: str, *, params=None) -> object:
    response = client.get(url, params=params, headers={"accept": "application/json"})
    response.raise_for_status()
    return json.loads(response.content, parse_float=Decimal, object_pairs_hook=_unique_keys)


def _market_quotes(
    client: httpx.Client, plan: dict[str, str], clock, provider: MarketProvider,
) -> tuple[dict[str, tuple[Decimal, datetime]], datetime]:
    ids = ",".join(sorted(set(plan.values())))
    if provider == "coingecko":
        coins = _provider_payload(client, f"{COINGECKO_BASE_URL}/simple/price", params={
            "ids": ids, "vs_currencies": "usd", "include_last_updated_at": "true",
        })
        time_key, price_key = "last_updated_at", "usd"
    else:
        document = _provider_payload(client, f"{DEFILLAMA_COINS_BASE_URL}/prices/current/{ids}")
        coins = document.get("coins") if isinstance(document, dict) else None
        time_key, price_key = "timestamp", "price"
    now = clock()
    if not isinstance(coins, dict):
        return {}, now
    quotes: dict[str, tuple[Decimal, datetime]] = {}
    for asset, provider_id in plan.items():
        row = coins.get(provider_id)
        timestamp = row.get(time_key) if isinstance(row, dict) else None
        price = row.get(price_key) if isinstance(row, dict) else None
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


def _collect(
    client: httpx.Client, plan: dict[str, str], clock, run: MarketRun,
) -> list[MarketObservation]:
    quotes, fetched_at = _market_quotes(client, plan, clock, run.provider)
    if not quotes:
        return []
    days = [stamp.date() for _, stamp in quotes.values()]
    # Fetch actual dated observations. A closure/weekend is represented by
    # an earlier source day, never by carrying a quote forward as a new one.
    start = min(days) - timedelta(days=7)
    end = max(days)
    document = _provider_payload(client, f"{FRANKFURTER_BASE_URL}/{start}..{end}",
                                 params={"from": "USD", "to": "EUR"})
    if (not isinstance(document, dict) or document.get("base") != "USD"
            or type(document.get("amount")) not in {int, Decimal} or document["amount"] != 1):
        return []
    rates = document.get("rates")
    if not isinstance(rates, dict):
        return []
    observations = [
        {"date": day, "base": "USD", "quote": "EUR", "rate": value["EUR"], "source": "frankfurter"}
        for day, value in rates.items() if isinstance(value, dict) and type(value.get("EUR")) in {int, Decimal}
    ]
    result = []
    for asset, (usd, stamp) in quotes.items():
        fx = select_fx_reference(observations, stamp.date())
        price = checked_eur_price(usd, fx.rate_eur_per_usd) if fx else None
        if fx is not None and price is not None:
            result.append(MarketObservation(
                provider=run.provider, source=f"{run.provider}:frankfurter", trigger=run.trigger,
                asset=asset, provider_id=plan[asset], price_usd=usd, price_eur=price,
                observed_at=stamp, fetched_at=fetched_at, fx_date=fx.reference_date, usd_eur=fx.rate_eur_per_usd,
            ))
    return result


class MarketObservationService:
    def __init__(self, store: DuckDbStore, *, clock=lambda: datetime.now(UTC)) -> None:
        self.store = store
        self.clock = clock
        self.journal = MarketJournal(store.path)

    def _plan(self, requested: list[str], snapshot: DuckDbStore, *, limit=MAX_ASSETS,
              reasons: dict[str, MarketSkipReason] | None = None,
              products: dict[str, MarketExchangeProduct] | None = None,
              gaps: dict[str, list[MarketExchangeGap]] | None = None) -> tuple[dict[str, _Instrument], set[str]]:
        prices = ExternalPriceBackfillService(snapshot)
        positions = {
            entry.asset.upper() for entry in BalanceLedgerBuilder(snapshot).positions()
            if entry.quantity > 0 and entry.asset.upper() != "EUR"
        }
        selected = sorted(positions & set(requested) if requested else positions)[:limit]
        with snapshot.connect() as connection:
            aliases = prices._alias_map(prices._load_assets(str(DEFAULT_CONFIG)))
            catalog = {k: a.coingecko_id for k, a in aliases.items()
                       if k in selected and k == a.symbol and a.coingecko_id and not a.operator_mapping}
            if catalog.get("SOL") == "wrapped-solana":
                catalog["SOL"] = "solana"  # Der historische SOL-Proxy ist kein Spot-Produkt.
            identities = AssetIdentityIndex(snapshot, connection=connection, market_exchange_columns=True,
                                            market_catalog=catalog)
            private = {
                value.lower() for row in connection.execute("select distinct wallet, account from canonical_events").fetchall()
                for value in row if value
            }
            risks = prices._token_risk_statuses()
            for symbol in selected:
                candidate = aliases.get(symbol)
                if (not candidate or candidate.operator_mapping or symbol != candidate.symbol
                        or symbol in NATIVE_PRICE_IDENTITIES or symbol == "WSOL"
                        or symbol in identities.identities or symbol in identities.problems
                        or symbol in identities.exchange_gaps or symbol in identities.market_products
                        or risks.get(symbol) == "spam_review"):
                    continue
                key = candidate.defillama_id or ""
                if key.startswith("solana:") and PROVIDER_ID.fullmatch(key):
                    mint = key.removeprefix("solana:")
                    if mint.lower() not in private:
                        proof = archived_market_identity(connection, symbol, mint)
                        if proof is not None:
                            identities.identities[symbol] = proof
            choices = prices._current_asset_plan(
                aliases, selected, risks, connection=connection, identity_index=identities,
            )
        plan = {}
        if reasons is None:
            reasons = {}
        for asset in set(requested) - positions:
            reasons[asset] = "market_no_position"
        for asset, (configured, reason) in choices.items():
            if reason or not configured:
                if reason in ("price_mapping_exchange_evidence_missing", "token_risk_spam_review"):
                    reasons[asset] = reason
                    if reason == "price_mapping_exchange_evidence_missing" and gaps is not None:
                        gaps[asset] = [
                            MarketExchangeGap(source=source, role=role, problem=problem, count=count)
                            for (source, role, problem), count in sorted(identities.exchange_gaps.get(asset, {}).items())
                        ]
                elif reason in ("asset_not_configured", "price_mapping_identity_unbound"):
                    reasons[asset] = "market_identity_unproved"
                else:
                    reasons[asset] = "market_identity_conflict"
                continue
            provider_id = configured.defillama_id
            if not provider_id and configured.coingecko_id:
                provider_id = f"coingecko:{configured.coingecko_id}"
            if not provider_id or not PROVIDER_ID.fullmatch(provider_id):
                continue
            # Keep bundled public listings for pre-existing manual DeFiLlama users.
            # Market-only exchange products never imply a blockchain or a tax price.
            identity = identities.identities.get(asset)
            product = identities.market_products.get(asset)
            if product and not identity:
                provider_id = "coingecko:" + product
            if identity is not None:
                if provider_id != identity.provider_id or identity.contract.lower() in private:
                    continue
            elif not provider_id.startswith("coingecko:"):
                continue
            native = NATIVE_PRICE_IDENTITIES.get(asset)
            native_id = (native[1] if native and asset in identities.native_assets
                         and configured.coingecko_id == native[1] else None)
            if configured.operator_mapping is not None and not (identity or native_id):
                continue
            plan[asset] = _Instrument(provider_id, native_id, bool(identity or native_id or product))
            if product and products is not None:
                products[asset] = MarketExchangeProduct(
                    rule=RULE_VERSION, sources=sorted(identities.market_sources[asset]), provider_id=provider_id,
                )
        return plan, set(requested or positions)

    @staticmethod
    def _matches(item: MarketObservation, plan: dict[str, _Instrument]) -> bool:
        binding = plan.get(item.asset)
        return binding is not None and binding.key(item.provider, item.trigger) == item.provider_id

    def _visible_observations(self, state: MarketState, run: MarketRun | None = None,
                              skipped_reasons: dict[str, MarketSkipReason] | None = None,
                              gaps: dict[str, list[MarketExchangeGap]] | None = None,
                              products: dict[str, MarketExchangeProduct] | None = None) -> list[MarketObservation]:
        skipped = set(run.skipped_assets) if run else set()
        if not state.observations and not skipped:
            return []
        assets = sorted({item.asset for item in state.observations} | skipped)
        # Aktuelle Diagnose auch für ältere Journale. Keine Rohdaten oder Fehlermeldungen ausgeben.
        reasons: dict[str, MarketSkipReason] = {}
        with self.store.read_existing_snapshot() as snapshot:
            plan, _ = self._plan(assets, snapshot, limit=MAX_OBSERVATIONS + MAX_ASSETS,
                                 reasons=reasons, gaps=gaps, products=products)
        if run and skipped_reasons is not None:
            for asset in run.skipped_assets:
                if asset in reasons:
                    skipped_reasons[asset] = reasons[asset]
                elif asset not in plan or not plan[asset].key(run.provider, run.trigger):
                    skipped_reasons[asset] = "market_provider_binding_missing"
                else:
                    skipped_reasons[asset] = "market_no_usable_quote"
        now = self.clock()
        return [item for item in state.observations
                if self._matches(item, plan) and item.observed_at <= item.fetched_at <= now]

    def _snapshot(self, state: MarketState, run: MarketRun | None) -> MarketObservationSnapshot:
        latest = {}
        reasons: dict[str, MarketSkipReason] = {}
        gaps: dict[str, list[MarketExchangeGap]] = {}
        products: dict[str, MarketExchangeProduct] = {}
        for item in self._visible_observations(state, run, reasons, gaps, products):
            current = latest.get(item.asset)
            if current is None or (item.observed_at, item.fetched_at) > (current.observed_at, current.fetched_at):
                latest[item.asset] = item
        values = [latest[symbol] for symbol in sorted(latest)]
        if run is None:
            return MarketObservationSnapshot(observations=values)
        status = self._run_status(run)
        return MarketObservationSnapshot(observations=values, request_id=run.request_id, status=status.status,
                                         reason=status.reason, attempted_requests=run.attempted_requests,
                                         skipped_assets=run.skipped_assets, skipped_reasons=reasons,
                                         exchange_products=products,
                                         exchange_gaps={key: gaps[key] for key in reasons if key in gaps})

    def _run_status(self, run: MarketRun) -> MarketRunStatus:
        if run.status == "running" and not self.journal.active():
            return run.model_copy(update={"status": "interrupted", "reason": "market_run_interrupted"})
        return run

    def snapshot(self) -> MarketObservationSnapshot:
        state = self.journal.read()
        return self._snapshot(state, state.runs[-1] if state.runs else None)

    def history(self, days: int) -> MarketObservationHistory:
        end = self.clock().astimezone(UTC).date()
        start = end - timedelta(days=days - 1)
        rows = [item for item in self._visible_observations(self.journal.read())
                if start <= item.observed_at.astimezone(UTC).date() <= end]
        return MarketObservationHistory(from_date=start, through_date=end, observations=rows)

    def schedule_status(self) -> MarketScheduleStatus:
        state, recovery = self.journal.read_schedule()
        now = self.clock().astimezone(UTC)
        backwards = state.clock_backwards(now)
        return MarketScheduleStatus(
            settings=state.schedule, revision=state.revision, recovery_key=recovery, clock_backwards=backwards,
            next_run_at=None if recovery or backwards else state.next_run(now),
            last_scheduled_at=state.last_scheduled_at,
            latest_run=self._run_status(state.runs[-1]) if state.runs else None,
            budget_day=now.date(), requests_today=state.requests_today if state.budget_day == now.date() else 0,
        )

    def configure(self, update: MarketScheduleUpdate) -> MarketScheduleStatus:
        with _refresh_lock(self.journal.lock_path):
            state = self.journal.read()
            now = self.clock().astimezone(UTC)
            if update.expected_revision != state.revision:
                raise MarketRevisionConflict("market_revision_conflict")
            if state.clock_backwards(now) and update.settings.enabled:
                raise MarketClockError("market_clock_backwards")
            recovery = self.journal.recovery_key(state)
            if recovery != update.confirm_recovery:
                raise MarketRecoveryRequired("market_recovery_required")
            state.schedule = update.settings
            state.revision = uuid4()
            state.effective_after = now
            state.last_seen_at = max(state.last_seen_at or now, now)
            if recovery:
                # Unbekannte ältere Reservierungen niemals am selben UTC-Tag freigeben.
                state.budget_day = max(state.budget_day or now.date(), now.date())
                state.requests_today = MAX_DAILY_REQUESTS
                state.effective_after = datetime.combine(state.budget_day, datetime.max.time(), UTC)
            for run in state.runs:
                if run.status == "running":
                    run.status, run.reason = "interrupted", "market_run_interrupted"
            self.journal.save(state)
        return self.schedule_status()

    def cancel(self, request_id: UUID) -> None:
        self.journal.cancel(request_id)

    def tick(self, stopping: Event | None = None) -> MarketObservationSnapshot | None:
        # Kein Lock, kein DB-Zugriff und kein Verzeichnis bei deaktiviertem Plan.
        initial = self.journal.read()
        if not initial.schedule.enabled:
            return None
        instant = self.clock().astimezone(UTC)
        due = initial.next_run(instant)
        # Ein nach Restore pausierter Timer darf die Bestätigung nicht durch
        # die Abrufsperre blockieren. Unter der Sperre erneut prüfen, bevor
        # ein inzwischen geänderter Stand eine Reservierung auslösen könnte.
        if due is None or due > instant or self.journal.recovery_key(initial):
            return None
        try:
            with _refresh_lock(self.journal.lock_path):
                state = self.journal.read()
                now = self.clock().astimezone(UTC)
                if (not state.schedule.enabled or state.clock_backwards(now)
                        or (stopping is not None and stopping.is_set()) or self.journal.recovery_key(state)):
                    return None
                slot = state.next_run(now)
                if slot is None or slot > now:
                    return None
                settings = state.schedule
                request = MarketObservationRefresh(request_id=uuid4(), max_requests=settings.max_requests,
                                                   assets=settings.assets, provider=settings.provider)
                run = state.start(now, request.request_id, daily=True, provider=request.provider)
                self.journal.save(state)
                return self._refresh(request, state, run, stopping)
        except MarketRefreshBusy:
            return None  # Der nächste Takt prüft das kurze Zeitfenster erneut.

    def refresh(self, request: MarketObservationRefresh) -> MarketObservationSnapshot:
        with _refresh_lock(self.journal.lock_path):
            state = self.journal.read()
            for run in state.runs:
                if run.request_id == request.request_id:
                    if run.status == "running":
                        run.status, run.reason = "interrupted", "market_run_interrupted"
                    return self._snapshot(state, run)
            if self.journal.recovery_key(state):
                raise MarketRecoveryRequired("market_recovery_required")
            run = state.start(self.clock().astimezone(UTC), request.request_id, daily=False, provider=request.provider)
            self.journal.save(state)
            return self._refresh(request, state, run, None)

    def _refresh(
        self, request: MarketObservationRefresh, state: MarketState, run: MarketRun, stopping: Event | None,
    ) -> MarketObservationSnapshot:
        signal = MarketCancellationSignal(self.journal, run.request_id, stopping)
        assets = [asset.upper() for asset in request.assets]
        with self.store.read_existing_snapshot() as snapshot:
            instruments, selected = self._plan(assets, snapshot)
        plan = {asset: key for asset, binding in instruments.items()
                if (key := binding.key(run.provider, run.trigger))}
        skipped = selected - plan.keys()
        found: list[MarketObservation] = []
        reason: MarketReason | None = None

        def reserve() -> None:
            now = self.clock().astimezone(UTC)
            if state.clock_backwards(now):
                raise RequestLimitError("market_clock_backwards")
            if state.budget_day is None or now.date() > state.budget_day:
                state.budget_day, state.requests_today = now.date(), 0
            if state.requests_today >= state.schedule.daily_limit:
                raise RequestLimitError("market_daily_budget_exhausted")
            state.last_seen_at = now
            state.requests_today += 1
            run.attempted_requests += 1
            self.journal.save(state)

        if not plan:
            reason = "market_no_eligible_assets"
        else:
            symbols = list(plan)
            try:
                with outbound_scope(deadline=time.time() + 30, max_requests=request.max_requests,
                                    reserve_request=reserve, cancel=signal):
                    with managed_client(timeout=8, max_response_bytes=512 * 1024) as client:
                        for offset in range(0, len(symbols), 25):
                            batch = {asset: plan[asset] for asset in symbols[offset:offset + 25]}
                            found.extend(_collect(client, batch, self.clock, run))
            except RequestCancelled:
                reason = "market_run_cancelled"
            except RequestLimitError as exc:
                if str(exc) == "market_clock_backwards":
                    reason = "market_clock_backwards"
                elif str(exc) in {"request_budget_exhausted", "market_daily_budget_exhausted"}:
                    reason = "market_budget_exhausted"
                else:
                    reason = "market_provider_unavailable"
            except (httpx.HTTPError, ValueError):
                reason = "market_provider_unavailable"

        with self.store.read_existing_snapshot() as snapshot:
            current, _ = self._plan(assets, snapshot)
            with _refresh_lock(self.journal.signal_lock, wait=True):
                if signal.is_set() or reason == "market_run_cancelled":
                    run.status, run.reason = "cancelled", "market_run_cancelled"
                else:
                    accepted = [item for item in found if self._matches(item, current)]
                    saved, full = _retain_observations(state, accepted)
                    run.skipped_assets = sorted(skipped | (plan.keys() - saved))[:MAX_ASSETS]
                    if full:
                        reason = "market_history_full"
                    run.reason = reason or ("market_quotes_incomplete" if run.skipped_assets else None)
                    run.status = "partial" if run.reason else "complete"
                self.journal.save(state)
        return self._snapshot(state, run)


def _retain_observations(state: MarketState, accepted: list[MarketObservation]) -> tuple[set[str], bool]:
    """Je UTC-Tag die neueste tatsächliche Beobachtung. Keine globale Löschung über die Hostuhr."""
    cache = {(item.asset, item.provider, item.provider_id, item.observed_at.astimezone(UTC).date()): item
             for item in state.observations}
    saved: set[str] = set()
    full = False
    for item in accepted:
        key = item.asset, item.provider, item.provider_id, item.observed_at.astimezone(UTC).date()
        previous = cache.get(key)
        if previous is None:
            series = [entry for entry in cache if entry[:3] == key[:3]]
            if len(series) >= 90 or len(cache) >= MAX_OBSERVATIONS:
                if not series or min(series)[3] >= key[3]:
                    full = True
                    continue
                del cache[min(series)]
        elif item.observed_at <= previous.observed_at:
            if (item.observed_at == previous.observed_at and item.price_eur == previous.price_eur
                    and item.price_usd == previous.price_usd and item.usd_eur == previous.usd_eur
                    and item.fx_date == previous.fx_date):
                saved.add(item.asset)
            continue
        cache[key] = item
        saved.add(item.asset)
    state.observations = sorted(cache.values(), key=lambda item: (item.observed_at, item.asset))
    return saved, full
