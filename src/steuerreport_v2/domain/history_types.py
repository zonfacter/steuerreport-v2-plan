"""Interne, geheimnisfreie Seitenvertraege fuer automatische Historienabrufe."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from datetime import datetime
from typing import Callable


@dataclass(frozen=True)
class HistoryTarget:
    source_ref: str
    label: str
    provider: str
    account: str
    wallet_address: str | None = None
    connection_id: str | None = None
    budget_groups: tuple[str, ...] = ()
    legacy_credentials: bool = False


@dataclass(frozen=True)
class HistoryOptions:
    start: datetime
    end: datetime
    symbols: tuple[str, ...] = ()
    public_rpc_only: bool = False
    rpc_provider: str | None = None
    inventory_job_id: str | None = None
    include_binance_earn: bool = False
    max_records: int = 100000


@dataclass(frozen=True)
class HistoryRecord:
    # Stable within one provider account, independent of page and job IDs.
    identity: str
    source: str
    rows: list[dict[str, object]]
    raw: dict[str, object]


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def record_digest(record: HistoryRecord) -> str:
    # Der Hash bindet die Transaktion. Abrufseiten und Zeitfenster können sich
    # bei einem unveränderten Reimport unterscheiden.
    raw = record.raw.get("transaction") if record.source == "solana_rpc" else record.raw.get("payload", record.raw)
    value = {**asdict(record), "raw": raw}
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


@dataclass(frozen=True)
class HistoryPage:
    records: list[HistoryRecord]
    cursor: dict[str, object]
    done: bool
    notes: tuple[str, ...] = ()
    requests: int = 0
    phase: str = "Transaktionen abrufen"
    # False unless the adapter can prove more than its own endpoint coverage.
    complete_history_proven: bool = False
    extra: dict[str, object] = field(default_factory=dict)


class HistoryFetchError(RuntimeError):
    def __init__(self, code: str, *, resumable: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.resumable = resumable


Checkpoint = Callable[[], None]
