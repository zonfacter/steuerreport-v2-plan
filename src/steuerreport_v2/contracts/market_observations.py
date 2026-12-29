from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


MarketAsset = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
MarketProvider = Literal["defillama", "coingecko"]
MarketTrigger = Literal["manual", "daily"]
MarketStatus = Literal["idle", "running", "complete", "partial", "interrupted", "cancelled"]
MarketSkipReason = Literal[
    "price_mapping_exchange_evidence_missing", "token_risk_spam_review", "market_identity_unproved",
    "market_identity_conflict", "market_provider_binding_missing", "market_no_position",
    "market_no_usable_quote",
]
MarketReason = Literal[
    "market_budget_exhausted",
    "market_provider_unavailable",
    "market_quotes_incomplete",
    "market_no_eligible_assets",
    "market_run_interrupted",
    "market_run_cancelled",
    "market_clock_backwards",
    "market_history_full",
]


class MarketObservation(BaseModel):
    asset: MarketAsset
    price_eur: Decimal = Field(gt=0, allow_inf_nan=False)
    price_usd: Decimal = Field(gt=0, allow_inf_nan=False)
    provider_id: str = Field(min_length=1, max_length=110)
    provider: MarketProvider = "defillama"
    source: Literal["defillama:frankfurter", "coingecko:frankfurter"] = "defillama:frankfurter"
    trigger: MarketTrigger = "manual"
    observed_at: AwareDatetime
    fetched_at: AwareDatetime
    fx_date: date
    usd_eur: Decimal = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def consistent_provider(self):
        if self.source != f"{self.provider}:frankfurter":
            raise ValueError("market_provider_mismatch")
        return self


class MarketObservationRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    provider: MarketProvider = "defillama"
    max_requests: int = Field(default=4, ge=1, le=12, strict=True)
    assets: list[MarketAsset] = Field(default_factory=list, max_length=50)


class MarketExchangeGap(BaseModel):
    source: str
    role: Literal["asset", "quote_asset", "fee_asset"]
    problem: Literal["original_missing", "source_mismatch", "identity_missing", "migration_unverified"]
    count: int = Field(gt=0)


class MarketExchangeProduct(BaseModel):
    rule: str
    sources: list[str]
    provider_id: str


class MarketObservationSnapshot(BaseModel):
    observations: list[MarketObservation] = Field(default_factory=list)
    attempted_requests: int = 0
    skipped_assets: list[str] = Field(default_factory=list)
    skipped_reasons: dict[str, MarketSkipReason] = Field(default_factory=dict)
    exchange_gaps: dict[str, list[MarketExchangeGap]] = Field(default_factory=dict)
    exchange_products: dict[str, MarketExchangeProduct] = Field(default_factory=dict)
    status: MarketStatus = "idle"
    request_id: UUID | None = None
    reason: MarketReason | None = None


class MarketSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, strict=True)
    time_local: str = Field(default="08:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    timezone: str = Field(default="Europe/Berlin", min_length=1, max_length=80)
    provider: MarketProvider = "defillama"
    max_requests: int = Field(default=4, ge=2, le=12, strict=True)
    daily_limit: int = Field(default=60, ge=1, le=60, strict=True)
    assets: list[MarketAsset] = Field(default_factory=list, max_length=50)

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("market_timezone_invalid") from None
        return name

    @model_validator(mode="after")
    def fits_budget(self):
        if self.enabled and self.max_requests > self.daily_limit:
            raise ValueError("market_schedule_budget_invalid")
        return self


class MarketScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: MarketSchedule
    expected_revision: UUID | None
    confirm_external: bool = Field(default=False, strict=True)
    confirm_recovery: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def explicit_activation(self):
        if self.settings.enabled and not self.confirm_external:
            raise ValueError("market_confirmation_required")
        return self


class MarketRunStatus(BaseModel):
    request_id: UUID
    provider: MarketProvider = "defillama"
    trigger: MarketTrigger = "manual"
    started_at: AwareDatetime
    attempted_requests: int = Field(default=0, ge=0, le=12)
    status: MarketStatus = "running"
    reason: MarketReason | None = None


class MarketScheduleStatus(BaseModel):
    settings: MarketSchedule
    revision: UUID | None
    recovery_key: str | None
    clock_backwards: bool
    next_run_at: AwareDatetime | None
    last_scheduled_at: AwareDatetime | None
    latest_run: MarketRunStatus | None
    requests_today: int
    budget_day: date


class MarketCancellation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID


class MarketObservationHistory(BaseModel):
    from_date: date
    through_date: date
    observations: list[MarketObservation]
