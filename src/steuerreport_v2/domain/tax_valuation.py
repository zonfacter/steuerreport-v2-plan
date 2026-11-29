from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, DecimalException, localcontext
import json
from urllib.parse import unquote

from pydantic import TypeAdapter

from steuerreport_v2.contracts.prices import PricePoint
from steuerreport_v2.contracts.tax_valuation import TaxPriceOrigin, TaxValuationEntry, TaxValuationEvidence
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.historical_fx import FX_POLICY_ID
from steuerreport_v2.domain.price_evidence import price_point_fingerprint
from steuerreport_v2.domain.price_policy import as_utc


_ENTRIES = TypeAdapter(list[TaxValuationEntry])


def unit_value(amount: Decimal | None, quantity: Decimal) -> Decimal | None:
    if amount is None or not quantity:
        return None
    with localcontext() as arithmetic:
        arithmetic.prec = 38
        return amount / quantity


def price_fields(point: PricePoint, origin: tuple[str, str] | None) -> dict:
    fields = {
        "price_id": point.price_id,
        "price_source": point.source,
        "price_reference_at": as_utc(point.priced_at),
        "price_origin": "price_point_only",
    }
    if origin and origin[0] == price_point_fingerprint(point):
        return {
            **fields, **TaxPriceOrigin.model_validate_json(origin[1]).model_dump(),
            "price_origin": "import_snapshot",
        }
    # Older backfills stored the exact FX input in the selected price's source
    # label. Its metadata is not a verified observation or a linked original.
    source, separator, encoded = point.source.partition(":fxref:")
    if not separator or ":usd_eur:v1_fx_cache:" not in source or len(encoded) > 4096:
        return fields
    try:
        metadata = json.loads(unquote(encoded, errors="strict"))
        if not isinstance(metadata, dict) or metadata.get("policy_id") != FX_POLICY_ID:
            return fields
        rate = Decimal(metadata["rate"])
        pair = metadata["base"], metadata["quote"]
        if not rate.is_finite() or rate <= 0 or pair not in {("USD", "EUR"), ("EUR", "USD")}:
            return fields
        reference_date = date.fromisoformat(metadata["reference_date"])
        provider = metadata["source"]
        if not isinstance(provider, str):
            return fields
        with localcontext() as arithmetic:
            arithmetic.prec = 60
            eur_rate = rate if pair == ("USD", "EUR") else Decimal(1) / rate
    except (DecimalException, KeyError, TypeError, ValueError):
        return fields
    return {
        **fields,
        "price_origin": "source_metadata",
        "price_original_currency": "USD",
        "fx_rate_to_eur": eur_rate,
        "fx_source": provider or None,
        "fx_date": reference_date,
    }


class TaxValuationRecorder:
    def __init__(self, store: DuckDbStore) -> None:
        self.entries: dict[str, dict[str, TaxValuationEntry]] = defaultdict(dict)
        with store.connect() as con:
            self.origins = {
                price_id: (fingerprint, data)
                for price_id, fingerprint, data in con.execute(
                    "select price_id, price_fingerprint, origin_json from historical_price_origins"
                ).fetchall()
            }
        self._price_fields: dict[str, dict] = {}

    def price_fields(self, point: PricePoint) -> dict:
        if point.price_id not in self._price_fields:
            self._price_fields[point.price_id] = price_fields(point, self.origins.get(point.price_id))
        return self._price_fields[point.price_id]

    def add(self, entry: TaxValuationEntry) -> None:
        key = entry.model_dump_json()
        self.entries[entry.source_event_id][key] = entry
        if entry.linked_event_id:
            self.entries[entry.linked_event_id][key] = entry

    def rows(self, run_id: str, at: datetime) -> list[tuple[str, str, datetime, str]]:
        return [
            (run_id, event_id, at, _ENTRIES.dump_json(list(entries.values())).decode("utf-8"))
            for event_id, entries in self.entries.items()
        ]


def read_tax_valuation(store: DuckDbStore, event_id: str) -> TaxValuationEvidence:
    with store.connect() as con:
        row = con.execute(
            """
            select newest.run_id, newest.fifo_method, newest.swap_valuation_method,
                   valuation.recorded_at, valuation.entries_json
            from canonical_events event
            left join (
                select run_id, fifo_method, swap_valuation_method, created_at
                from tax_run_summaries order by created_at desc, run_id desc limit 1
            ) newest on true
            left join tax_event_valuation_evidence valuation
                on valuation.run_id = newest.run_id and valuation.event_id = event.event_id
            where event.event_id = ?
            """,
            [event_id],
        ).fetchone()
    if row is None:
        raise LookupError("activity_event_not_found")
    run_id, method, swap_method, created_at, data = row
    return TaxValuationEvidence(
        event_id=event_id, status="recorded" if data is not None else "not_recorded",
        run_id=run_id, fifo_method=method, swap_valuation_method=swap_method,
        recorded_at=as_utc(created_at) if data is not None else None,
        entries=_ENTRIES.validate_json(data) if data is not None else [],
    )
