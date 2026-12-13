from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel
from pydantic import Field


BMF_SPLIT_SWAP_VALUATION_METHOD = "bmf_split_swap_v1"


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
    reference_amount_eur: Decimal | None = None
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
    swap_effect: Literal["disposal_proceeds", "acquisition_cost"] | None = None
    swap_price_basis: Literal["received", "given", "given_fallback"] | None = None
    swap_valuation_method: Literal["bmf_split_swap_v1"] | None = None


class TaxValuationEvidence(BaseModel):
    schema_version: Literal["tax-valuation-evidence-v1"] = "tax-valuation-evidence-v1"
    event_id: str
    status: Literal["recorded", "not_recorded"]
    run_id: str | None = None
    fifo_method: str | None = None
    swap_valuation_method: str | None = None
    recorded_at: datetime | None = None
    entries: list[TaxValuationEntry]


class TaxYearValuationEvent(BaseModel):
    event_id: str
    event_type: str
    event_at: datetime
    raw_object_id: str | None = None
    scope: Literal["reporting_year", "fifo_link"]
    status: Literal["recorded", "not_recorded", "inconsistent_run", "invalid"]
    entries: list[TaxValuationEntry] = Field(default_factory=list)


class TaxYearValuationEvidence(BaseModel):
    schema_version: Literal["tax-year-applied-valuations-v1"] = "tax-year-applied-valuations-v1"
    year: int
    reporting_timezone: str
    run_id: str | None = None
    recorded_at: datetime | None = None
    fifo_method: str | None = None
    swap_valuation_method: str | None = None
    events: list[TaxYearValuationEvent]
