from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints


MarketAsset = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
MarketStatus = Literal["idle", "running", "complete", "partial", "interrupted"]
MarketReason = Literal[
    "market_budget_exhausted",
    "market_provider_unavailable",
    "market_quotes_incomplete",
    "market_no_eligible_assets",
    "market_run_interrupted",
]


class MarketObservation(BaseModel):
    asset: MarketAsset
    price_eur: Decimal = Field(gt=0, allow_inf_nan=False)
    price_usd: Decimal = Field(gt=0, allow_inf_nan=False)
    provider_id: str = Field(min_length=1, max_length=110)
    provider: Literal["defillama"] = "defillama"
    source: Literal["defillama:frankfurter"] = "defillama:frankfurter"
    observed_at: AwareDatetime
    fetched_at: AwareDatetime
    fx_date: date
    usd_eur: Decimal = Field(gt=0, allow_inf_nan=False)


class MarketObservationRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    max_requests: int = Field(default=4, ge=1, le=12, strict=True)
    assets: list[MarketAsset] = Field(default_factory=list, max_length=50)


class MarketObservationSnapshot(BaseModel):
    observations: list[MarketObservation] = Field(default_factory=list)
    attempted_requests: int = 0
    skipped_assets: list[str] = Field(default_factory=list)
    status: MarketStatus = "idle"
    request_id: UUID | None = None
    reason: MarketReason | None = None
