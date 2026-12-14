"""Privates Marktjournal, atomare Reservierungen und Sperre nach unklarem Restore."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile
from threading import Event
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field

from steuerreport_v2.contracts.market_observations import MarketObservation, MarketProvider, MarketRunStatus, MarketSchedule
from steuerreport_v2.domain.market_schedule import next_slot
from steuerreport_v2.paths import PROJECT_ROOT
from steuerreport_v2.private_settings import private_state_root


MAX_OBSERVATIONS = 4096
MAX_JOURNAL_RUNS = 256
MAX_DAILY_REQUESTS = 60
MAX_ASSETS = 100
MAX_STATE_BYTES = 4 * 1024 * 1024


class MarketRefreshBusy(RuntimeError):
    pass


class MarketJournalFull(RuntimeError):
    pass


class MarketRevisionConflict(RuntimeError):
    pass


class MarketClockError(RuntimeError):
    pass


class MarketRecoveryRequired(RuntimeError):
    pass


class MarketRunFinished(RuntimeError):
    pass


class MarketRun(MarketRunStatus):
    skipped_assets: list[str] = Field(default_factory=list, max_length=MAX_ASSETS)


class MarketState(BaseModel):
    observations: list[MarketObservation] = Field(default_factory=list, max_length=MAX_OBSERVATIONS)
    runs: list[MarketRun] = Field(default_factory=list, max_length=MAX_JOURNAL_RUNS)
    budget_day: date | None = None
    requests_today: int = Field(default=0, ge=0, le=MAX_DAILY_REQUESTS)
    schedule: MarketSchedule = Field(default_factory=MarketSchedule)
    revision: UUID | None = None
    generation: UUID | None = None
    effective_after: AwareDatetime | None = None
    last_scheduled_at: AwareDatetime | None = None
    last_scheduled_day: date | None = None
    last_seen_at: AwareDatetime | None = None

    def clock_backwards(self, now: datetime) -> bool:
        return bool((self.last_seen_at and self.last_seen_at > now)
                    or (self.budget_day and self.budget_day > now.date()))

    def next_run(self, now: datetime) -> datetime | None:
        return next_slot(self.schedule, now, effective_after=self.effective_after,
                         last_run=self.last_scheduled_at, last_day=self.last_scheduled_day)

    def start(self, now: datetime, request_id: UUID, *, daily: bool, provider: MarketProvider) -> MarketRun:
        if self.clock_backwards(now):
            raise MarketClockError("market_clock_backwards")
        self.runs = [run for run in self.runs if run.started_at >= now - timedelta(days=7)]
        if len(self.runs) == MAX_JOURNAL_RUNS:
            raise MarketJournalFull("market_refresh_rate_limited")
        if daily:
            self.last_scheduled_at = now
            self.last_scheduled_day = now.astimezone(ZoneInfo(self.schedule.timezone)).date()
        self.last_seen_at = now
        for run in self.runs:
            if run.status == "running":
                run.status, run.reason = "interrupted", "market_run_interrupted"
        run = MarketRun(request_id=request_id, started_at=now, provider=provider, trigger="daily" if daily else "manual")
        self.runs.append(run)
        return run


def _read_bytes(path: Path, limit: int) -> bytes | None:
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError("market_state_path_invalid")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("market_state_path_invalid")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("market_state_too_large")
    return data


def _write_bytes(path: Path, content: bytes) -> None:
    if path.is_symlink():
        raise OSError("market_state_path_invalid")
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
def _refresh_lock(path: Path, *, wait: bool = False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError("market_state_path_invalid")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise MarketRefreshBusy("market_refresh_in_progress") from None
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_ino != path.stat(follow_symlinks=False).st_ino):
            raise OSError("market_lock_changed")
        yield
    finally:
        os.close(descriptor)


def _refresh_active(path: Path) -> bool:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("market_lock_invalid")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(descriptor)


class MarketJournal:
    def __init__(self, database: Path):
        self.directory = private_state_root() / "market-observations"
        if self.directory.resolve().is_relative_to(PROJECT_ROOT.resolve()):
            raise ValueError("market_state_path_invalid")
        self.path = self.directory / "state.json"
        self.lock_path = self.directory / "refresh.lock"
        self.signal_lock = self.directory / "signal.lock"
        self.signal = self.directory / "cancel"
        self.guard = self.directory.parent / "market-observations.guard"
        self.database = database.resolve()

    def read(self) -> MarketState:
        data = _read_bytes(self.path, MAX_STATE_BYTES)
        return MarketState.model_validate_json(data) if data is not None else MarketState()

    @contextmanager
    def _commit_lock(self, mode: int):
        # Das Verzeichnis bleibt über beide atomaren Dateitausche erhalten.
        # Der GET benötigt dadurch weder eine neue Datei noch das lange Job-Lock.
        descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, mode)
            yield
        finally:
            os.close(descriptor)

    def read_schedule(self) -> tuple[MarketState, str | None]:
        if not self.directory.exists():
            state = MarketState()
            return state, self.recovery_key(state)
        with self._commit_lock(fcntl.LOCK_SH):
            state = self.read()
            return state, self.recovery_key(state)

    def _anchor(self, state: MarketState, count: int) -> bytes:
        # Für eine restaurierte Datei ist selbst dieselbe UUID kein Beleg
        # eines fortlaufenden Betriebs. Das langlebige Lock bleibt am Host.
        info = self.lock_path.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("market_lock_invalid")
        identity = (self.database, info.st_dev, info.st_ino, info.st_ctime_ns)
        critical = state.model_dump_json(exclude={"observations", "runs", "requests_today"})
        signature = hashlib.sha256(f"{identity} {critical} {count}".encode()).hexdigest()
        return f"{count:02d}:{signature}".encode()

    def recovery_key(self, state: MarketState) -> str | None:
        anchor = _read_bytes(self.guard, 128)
        if (anchor is None and state.generation is None and state.revision is None
                and not state.schedule.enabled and state.effective_after is None):
            return None  # Neuinstallation oder rein manueller Bestand vor dem Tagesabruf.
        if anchor and state.generation is not None and anchor[:2].isdigit():
            count = int(anchor[:2])
            try:
                if count <= state.requests_today and anchor == self._anchor(state, count):
                    return None
            except FileNotFoundError:
                pass
        return hashlib.sha256((anchor or b"") + state.model_dump_json().encode()).hexdigest()

    def save(self, state: MarketState) -> None:
        # Beide Dateien müssen vor jedem Versand dauerhaft sein. Ein Absturz
        # dazwischen hält weitere Abrufe bis zur bestätigten Wiederaufnahme an.
        state.generation = uuid4()
        content = state.model_dump_json().encode()
        if len(content) > MAX_STATE_BYTES:
            raise ValueError("market_state_too_large")
        signature = self._anchor(state, state.requests_today)
        with self._commit_lock(fcntl.LOCK_EX):
            _write_bytes(self.path, content)
            _write_bytes(self.guard, signature)

    def active(self) -> bool:
        return _refresh_active(self.lock_path)

    def cancel(self, request_id: UUID) -> None:
        # Die kurze Signalsperre umfasst nur Abbruch und Abschluss, niemals Netz-I/O.
        with _refresh_lock(self.signal_lock, wait=True):
            state = self.read()
            run = state.runs[-1] if state.runs else None
            if run is None or run.request_id != request_id or run.status != "running" or not self.active():
                raise MarketRunFinished("market_run_finished")
            _write_bytes(self.signal, request_id.bytes)


class MarketCancellationSignal:
    def __init__(self, journal: MarketJournal, request_id: UUID, stopping: Event | None):
        self.journal = journal
        self.request_id = request_id
        self.stopping = stopping

    def is_set(self) -> bool:
        return ((self.stopping is not None and self.stopping.is_set())
                or _read_bytes(self.journal.signal, 16) == self.request_id.bytes)
