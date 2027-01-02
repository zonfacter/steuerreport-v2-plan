"""Lesende Bedienvertraege; keine neue Steuer- oder Freigaberegel."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from steuerreport_v2.contracts.events import CanonicalEvent, EventType
from steuerreport_v2.contracts.exports import ExportWarning
from steuerreport_v2.contracts.product_readiness import ProductReadinessReport
from steuerreport_v2.contracts.review import ReviewGate
from steuerreport_v2.contracts.review import ReviewTask, ReviewTaskCategory, ReviewTaskPriority
from steuerreport_v2.contracts.sources import SourceConnectorAttempt, SourceDetail


class ActivityQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["events", "ledger"] = "events"
    year: int | None = Field(default=None, ge=2000, le=2100)
    start: date | None = None
    end: date | None = None
    source_ref: str | None = Field(default=None, pattern=r"^s_[a-f0-9]{20}$")
    account_ref: str | None = Field(default=None, pattern=r"^a_[a-f0-9]{20}$")
    asset: str | None = Field(default=None, max_length=128)
    event_type: EventType | None = None
    hint: Literal["all", "present", "none"] = "all"
    search: str = Field(default="", max_length=200)
    sort: Literal["newest", "oldest"] = "newest"
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: Literal[10, 25, 50, 100] = 25

    @model_validator(mode="after")
    def dates_in_order(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("activity_date_range_invalid")
        return self


class ActivityRow(BaseModel):
    row_id: str
    event: CanonicalEvent
    has_hint: bool
    corrected: bool
    ledger_asset: str | None = None
    ledger_quantity: Decimal | None = None
    ledger_account: str | None = None


class ActivityPage(BaseModel):
    generated_at: datetime
    rows: list[ActivityRow]
    total: int
    page: int
    page_size: int
    pages: int
    mode: Literal["events", "ledger"]
    timezone: str = "Europe/Berlin"
    account_label: str | None = None
    hint_scope: str = "Unbekannter Ereignistyp, fehlender Rohbeleg oder nicht zugeordneter FIFO-Abgang; keine vollstaendige Review-Freigabe."


class ActivityExport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: ActivityQuery = Field(default_factory=ActivityQuery)
    scope: Literal["filtered", "selected", "all"]
    selected_ids: list[str] = Field(default_factory=list, max_length=1000)


class ActivityDetail(BaseModel):
    event: CanonicalEvent
    raw: dict[str, object] | None = None
    ledger: list[dict[str, object]] = Field(default_factory=list)
    tax_lines: list[dict[str, object]] = Field(default_factory=list)
    corrections: list[dict[str, object]] = Field(default_factory=list)
    decisions: list[dict[str, object]] = Field(default_factory=list)
    ledger_count: int = 0
    tax_lines_count: int = 0
    details_limit: int = 200
    transfer_relationship: str = "Keine automatische Zuordnung zu einem Transferpartner; Kandidaten separat pruefen."


class WorkspaceSource(BaseModel):
    ref: str
    label: str
    source_type: str
    legacy_source_id: str | None = None
    connector_id: str | None = None
    connection_id: str | None = None
    connection_status: str
    ownership_status: str = "not_assessed"
    wallet_address: str | None = None
    last_success_at: datetime | None = None
    last_attempt: SourceConnectorAttempt | None = None
    freshness: str = "missing"
    value_eur: Decimal | None = None
    value_basis: str = "unavailable"
    ledger_value_eur: Decimal | None = None
    live_assets_count: int | None = None
    live_unpriced_assets_count: int | None = None
    live_value_eur: Decimal | None = None
    live_balance_status: Literal["available", "confirmed_empty"] | None = None
    events_count: int = 0
    imports_count: int = 0
    issues_count: int = 0
    price_issues_count: int = 0
    reconciliation_issues_count: int = 0
    review_tasks_count: int = 0
    blocking_review_tasks_count: int = 0
    review_reconciliation_tasks_count: int = 0
    ambiguous_review_tasks_count: int = 0
    reconciliation_status: str = "not_assessed"
    can_sync: bool = False
    warning: str | None = None


class WorkspaceSources(BaseModel):
    generated_at: datetime
    sources: list[WorkspaceSource]
    events_count: int
    methodology: str


class WorkspaceReviewItem(BaseModel):
    task: ReviewTask
    event_ids: list[str] = Field(default_factory=list)
    raw_evidence_by_event: dict[str, str] = Field(default_factory=dict)
    source_ref: str | None = None
    candidate_source_refs: list[str] = Field(default_factory=list)
    account: str | None = None
    account_ref: str | None = None
    context_status: Literal["matched", "ambiguous", "unresolved", "global"] = "unresolved"
    context_label: str = "Fachliche Prüfung"
    context_note: str = "Keine eindeutige Quellenzuordnung vorhanden."


class WorkspaceLiveAsset(BaseModel):
    asset: str
    quantity: Decimal
    price_eur: Decimal | None = None
    value_eur: Decimal | None = None
    price_source: str | None = None
    priced_at: datetime | None = None
    price_status: str = "missing"


class WorkspaceLiveBalance(BaseModel):
    fetched_at: datetime
    status: Literal["available", "confirmed_empty"]
    assets: list[WorkspaceLiveAsset] = Field(default_factory=list)
    value_eur: Decimal | None = None
    unpriced_assets_count: int = 0
    sources: list[str] = Field(default_factory=list)


class WorkspaceSourceDetail(BaseModel):
    source: WorkspaceSource
    valuation: SourceDetail | None = None
    live_balance: WorkspaceLiveBalance | None = None
    evidence: dict[str, object] = Field(default_factory=dict)
    review_tasks: list[WorkspaceReviewItem] = Field(default_factory=list)
    review_tasks_limit: int = 50


class DashboardSource(BaseModel):
    """Felder der Dashboardansicht ohne Adressen, Verbindungsdaten und Prüfaufgaben."""

    ref: str
    label: str
    events_count: int
    value_basis: str
    value_eur: Decimal | None
    live_balance_status: Literal["available", "confirmed_empty"] | None
    live_value_eur: Decimal | None
    live_assets_count: int | None
    live_unpriced_assets_count: int | None
    last_success_at: datetime | None


class WorkspaceStatus(BaseModel):
    dashboard_sources: list[DashboardSource] | None = None
    generated_at: datetime
    year: int
    available_years: list[int] = Field(default_factory=list)
    events_count: int
    year_events_count: int = 0
    imports_count: int
    balance_entries: int
    owned_sources_count: int
    last_import_at: datetime | None = None
    calculation_at: datetime | None = None
    calculation_stale: bool = False
    review: ReviewGate
    readiness: ProductReadinessReport
    preview_available: bool
    final_available: bool
    export_warnings: list[ExportWarning] = Field(default_factory=list)
    summary: str
    next_section: Literal["sources", "import", "dashboard", "review", "tax", "export"]
    next_action: str
    dimensions: dict[str, str]


class WorkspaceReviewQuery(BaseModel):
    task_id: str | None = Field(default=None, max_length=200)
    model_config = ConfigDict(extra="forbid")
    search: str = Field(default="", max_length=200)
    category: ReviewTaskCategory | None = None
    priority: ReviewTaskPriority | None = None
    year: int | None = Field(default=None, ge=2000, le=2100)
    source_ref: str | None = Field(default=None, pattern=r"^s_[a-f0-9]{20}$")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: Literal[10, 25, 50, 100] = 25


class WorkspaceReviewPage(BaseModel):
    generated_at: datetime
    items: list[WorkspaceReviewItem]
    total: int
    page: int
    pages: int
    page_size: int
    blocking_total: int
    unfiltered_total: int
