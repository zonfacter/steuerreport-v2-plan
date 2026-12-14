"""Tägliche Marktbeobachtungen ohne Nachholschleife oder stilles Opt-in."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
import logging
from threading import Event
from zoneinfo import ZoneInfo

from steuerreport_v2.contracts.market_observations import MarketSchedule


CHECK_SECONDS = 15
GRACE = timedelta(minutes=15)
logger = logging.getLogger(__name__)


def next_slot(
    settings: MarketSchedule,
    now: datetime,
    *,
    effective_after: datetime | None,
    last_run: datetime | None,
    last_day: date | None,
) -> datetime | None:
    """Nur heutige und künftige Termine. Herbst: erstes Vorkommen, Frühjahr: um die Lücke verschoben."""
    if not settings.enabled or effective_after is None:
        return None
    zone = ZoneInfo(settings.timezone)
    today = now.astimezone(zone).date()
    # Beim Zeitzonenwechsel sowohl den ursprünglich als auch den aktuell
    # belegten Kalendertag sperren. Kein Doppelstart nach einer Umstellung.
    first_day = max(
        today,
        (last_day + timedelta(days=1)) if last_day else today,
        (last_run.astimezone(zone).date() + timedelta(days=1)) if last_run else today,
        effective_after.astimezone(zone).date(),
    )
    for offset in range(3):
        day = first_day + timedelta(days=offset)
        slot = datetime.combine(day, time.fromisoformat(settings.time_local), zone).astimezone(UTC)
        if slot > effective_after and now < slot + GRACE and slot.astimezone(zone).date() == day:
            return slot
    return None


@asynccontextmanager
async def market_worker(tick: Callable[[Event], None]):
    """Nur der ASGI-Lebenszyklus startet die Prüfung. Niemals GET oder eine geöffnete Ansicht."""
    stopping = asyncio.Event()
    cancel = Event()

    async def watch() -> None:
        failed = False
        while not stopping.is_set():
            try:
                await asyncio.wait_for(stopping.wait(), timeout=CHECK_SECONDS)
            except TimeoutError:
                try:
                    await asyncio.to_thread(tick, cancel)
                    failed = False
                except Exception:
                    # Keine fremden URLs, Datenbankpfade oder Antwortinhalte protokollieren.
                    if not failed:
                        logger.warning("Marktpreis-Zeitplan nicht verfügbar. Lokale Einstellungen prüfen.")
                    failed = True

    task = asyncio.create_task(watch())
    try:
        yield
    finally:
        cancel.set()
        stopping.set()
        await task
