from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel
from pydantic import Field


class TaxPriceOrigin(BaseModel):
    price_observed_at: datetime | None = None
    price_original_currency: Literal["USD", "EUR"] | None = None
    price_original_value: Decimal | None = None
    fx_rate_to_eur: Decimal | None = None
    fx_source: str | None = None
    fx_date: date | None = None
    import_preview_id: str | None = None
    source_sha256: list[str] = Field(default_factory=list)


class TaxValuationEntry(TaxPriceOrigin):
    role: Literal["trade_buy", "trade_sell", "swap", "fee", "service_swap", "service_swap_fee", "acquisition"]
    asset: str
    quantity: Decimal
    amount_eur: Decimal | None = None
    unit_price_eur: Decimal | None = None
    method: Literal["booked_eur", "eur_identity", "historical_price", "missing_price", "quantity_only", "receipt_eur"]
    valuation_at: datetime
    source_event_id: str
    linked_event_id: str | None = None
    transaction_asset: str | None = None
    transaction_quantity: Decimal | None = None
    transaction_unit_price_eur: Decimal | None = None
    allocation: str | None = None
    price_id: str | None = None
    price_source: str | None = None
    price_reference_at: datetime | None = None
    price_origin: Literal["import_snapshot", "source_metadata", "price_point_only"] | None = None


class TaxValuationEvidence(BaseModel):
    schema_version: Literal["tax-valuation-evidence-v1"] = "tax-valuation-evidence-v1"
    event_id: str
    status: Literal["recorded", "not_recorded"]
    run_id: str | None = None
    fifo_method: str | None = None
    recorded_at: datetime | None = None
    entries: list[TaxValuationEntry]
