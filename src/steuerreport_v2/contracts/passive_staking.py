from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PassiveStakingReview(BaseModel):
    event_id: str
    event_time_utc: datetime
    year: int
    asset: str
    quantity: Decimal
    gross_eur: Decimal
    raw_object_id: str
    raw_sha256: str
    input_sha256: str
    state: Literal["unreviewed", "confirmed", "revoked", "stale"] = "unreviewed"
    decision_id: str | None = None


class PassiveStakingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: Literal["confirm", "revoke"]
    rationale: str = Field(min_length=12, max_length=1000)
