from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import ExitStack, closing
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory

from steuerreport_v2.contracts.prices import (
    PricePointCreate,
    V1FxCacheImportPreview,
    V1FxCacheImportRow,
    V1FxCachePreviewBinding,
)
from steuerreport_v2.contracts.valuation import PriceRequirementItem
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.external_price_backfill import checked_eur_price
from steuerreport_v2.domain.historical_fx import cache_fx_reference
from steuerreport_v2.domain.valuation import PriceCoverageService
from steuerreport_v2.paths import PROJECT_ROOT


_PROVIDER_ID_FIELDS = {"coingecko_history": "coingecko_id", "yahoo_finance_history": "yahoo_ticker"}


def _configured_provider_ids() -> dict[tuple[str, str], set[str]]:
    try:
        document = json.loads((PROJECT_ROOT / "configs/crypto_price_sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict) or not isinstance(document.get("assets"), list):
        return {}
    ids: dict[tuple[str, str], set[str]] = {}
    for asset in document["assets"]:
        if not isinstance(asset, dict):
            continue
        keys = [asset.get("symbol")]
        for field in ("store_keys", "aliases"):
            if isinstance(asset.get(field), list):
                keys.extend(asset[field])
        for provider, field in _PROVIDER_ID_FIELDS.items():
            identifier = asset.get(field)
            if isinstance(identifier, str) and identifier:
                for key in keys:
                    if isinstance(key, str) and key:
                        ids.setdefault((key.upper(), provider), set()).add(identifier)
    return ids


def _asset_evidence_review(asset, day, row, configured_ids) -> dict[str, str]:
    source = str(row["source"] or "")
    provider, _, identifier = source.partition(":")
    expected = configured_ids.get((asset.upper(), provider), set())
    identity_reason = None
    if provider not in _PROVIDER_ID_FIELDS or not identifier:
        identity_reason = "asset_provider_id_missing"
    elif not expected:
        identity_reason = "asset_provider_mapping_missing"
    elif len(expected) != 1:
        identity_reason = "asset_provider_mapping_ambiguous"
    elif identifier not in expected:
        identity_reason = "asset_provider_id_mismatch"

    source_day = row["source_rate_date"]
    day_reason = None
    if source_day is None or source_day == "":
        day_reason = "asset_source_day_missing"
    else:
        try:
            observed = date.fromisoformat(source_day)
            if observed.isoformat() != source_day:
                raise ValueError
        except (TypeError, ValueError):
            day_reason = "asset_source_day_invalid"
        else:
            if observed > day:
                day_reason = "asset_source_day_future"
            elif observed < day:
                day_reason = "asset_source_day_mismatch"

    reason = day_reason or identity_reason
    if reason is None:
        return {}
    return {
        "asset": asset, "price_date": day.isoformat(), "status": "review_only",
        "reason": reason,
        "asset_source": source, "asset_source_rate_date": str(source_day or ""),
        **({"identity_reason": identity_reason} if identity_reason else {}),
        **({"source_day_reason": day_reason} if day_reason else {}),
    }


class V1FxCacheEvidenceError(ValueError):
    """Fester Fehlercode ohne Inhalte der eingereichten Originale."""


class V1FxCacheImporter:
    def __init__(self, store: DuckDbStore) -> None:
        self.store = store

    def preview(self, db_path: str) -> V1FxCacheImportPreview:
        preview, _ = self._preview(db_path, configured_ids=_configured_provider_ids())
        return preview

    def bound_candidate(
        self, db_path: str, binding: V1FxCachePreviewBinding, asset: str, price_date: date
    ) -> V1FxCacheImportRow:
        """Prueft den gesamten Kandidatenbestand, auch jenseits der Vorschaugrenze."""
        preview, rows = self._preview(db_path, configured_ids=_configured_provider_ids())
        if preview.binding != binding:
            raise V1FxCacheEvidenceError("v1_fx_cache_evidence_basis_changed")
        candidates = [row for row in rows if row.asset == asset.upper() and row.price_date == price_date]
        # Mehrere Bedarfsrollen koennen dieselbe bereits gepruefte Kurszeile projizieren.
        if not candidates or any(candidate != candidates[0] for candidate in candidates[1:]):
            raise V1FxCacheEvidenceError("v1_fx_cache_evidence_candidate_missing")
        return candidates[0]

    def to_price_points(
        self,
        db_path: str,
        confidence: Decimal,
    ) -> tuple[V1FxCacheImportPreview, list[PricePointCreate]]:
        """Legacy-Rechenkern fuer Referenztests; keine belegte Uebernahmefreigabe."""
        preview, importable = self._preview(db_path, configured_ids=None)
        prices = [
            PricePointCreate(
                asset=row.asset,
                price_eur=row.price_eur,
                priced_at=datetime.combine(row.price_date, datetime.min.time(), tzinfo=timezone.utc),
                source=f"v1_fx_cache:{row.asset_source}:usd_eur:{row.fx_source}",
                confidence=confidence,
            )
            for row in importable
        ]
        return preview, prices

    def _preview(self, db_path, *, configured_ids):
        path = Path(db_path)
        report = PriceCoverageService(self.store).requirements()
        requirements = report.requirements
        try:
            path = path.expanduser()
            if not path.exists():
                return self._unavailable(path, requirements, "v1_db_missing"), []
        except (OSError, RuntimeError):
            if configured_ids is None:
                raise
            return self._unavailable(path, requirements, "v1_db_snapshot_unavailable"), []

        binding = None
        try:
            with ExitStack() as stack:
                source = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)))
                source.execute("begin")
                if configured_ids is not None:
                    source, digest = self._snapshot(source, stack)
                    mapping = sorted((asset, provider, sorted(ids)) for (asset, provider), ids in configured_ids.items())
                    binding = V1FxCachePreviewBinding(
                        sqlite_snapshot_sha256=digest,
                        requirements_sha256=hashlib.sha256(report.model_dump_json().encode("utf-8")).hexdigest(),
                        provider_mapping_sha256=hashlib.sha256(json.dumps(mapping).encode("utf-8")).hexdigest(),
                    )
                source.row_factory = sqlite3.Row
                importable, missing, missing_asset_usd, missing_usd_eur = self._collect(source, requirements, configured_ids)
        except (OSError, sqlite3.Error):
            if configured_ids is None:
                raise
            return self._unavailable(path, requirements, "v1_db_snapshot_unavailable"), []

        return V1FxCacheImportPreview(
            db_path=str(path),
            requirements_count=len(requirements),
            importable_count=len(importable),
            missing_asset_usd_count=missing_asset_usd,
            missing_usd_eur_count=missing_usd_eur,
            binding=binding,
            importable=importable[:200],
            missing=missing[:200],
        ), importable

    @staticmethod
    def _snapshot(source: sqlite3.Connection, stack: ExitStack) -> tuple[sqlite3.Connection, str]:
        # A read transaction pins the latest committed WAL view. Do not copy raw files or open the live cache as immutable.
        source.execute("select count(*) from sqlite_schema").fetchone()
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="steuerreport-v1-fx-")))
        page_count = source.execute("pragma page_count").fetchone()[0]
        page_size = source.execute("pragma page_size").fetchone()[0]
        if page_count * page_size > shutil.disk_usage(directory).free:
            raise OSError("v1_fx_snapshot_insufficient_space")
        path = directory / "snapshot.sqlite"
        with closing(sqlite3.connect(path)) as destination:
            source.backup(destination)
            destination.execute("pragma journal_mode=delete").fetchone()
            if destination.execute("pragma quick_check(1)").fetchone() != ("ok",):
                raise sqlite3.DatabaseError("v1_fx_snapshot_integrity_check_failed")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        snapshot = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)))
        return snapshot, digest

    @staticmethod
    def _unavailable(path, requirements, reason) -> V1FxCacheImportPreview:
        return V1FxCacheImportPreview(
            db_path=str(path),
            requirements_count=len(requirements),
            importable_count=0,
            missing_asset_usd_count=len(requirements),
            missing_usd_eur_count=0,
            source_issue=reason,
            importable=[],
            missing=[{"asset": item.asset, "price_date": item.price_date.isoformat(), "reason": reason}
                     for item in requirements[:200]],
        )

    def _collect(
        self,
        con: sqlite3.Connection,
        requirements: list[PriceRequirementItem],
        configured_ids: dict[tuple[str, str], set[str]] | None,
    ) -> tuple[list[V1FxCacheImportRow], list[dict[str, str]], int, int]:
        importable: list[V1FxCacheImportRow] = []
        missing: list[dict[str, str]] = []
        missing_asset_usd = 0
        missing_usd_eur = 0
        columns = {row[1] for row in con.execute("pragma table_info(fx_cache)")}
        if not {"rate_date", "base_ccy", "quote_ccy", "rate", "source"} <= columns:
            raise sqlite3.DatabaseError("v1_fx_snapshot_schema_incomplete")
        has_source_day = "source_rate_date" in columns
        for item in requirements:
            date_str = item.price_date.isoformat()
            asset_rows = self._fx_exact_rows(con, date_str, item.asset, "USD", has_source_day=has_source_day)
            if not asset_rows:
                missing_asset_usd += 1
                missing.append({"asset": item.asset, "price_date": date_str, "reason": "asset_usd_missing"})
                continue
            review_row = {"asset": item.asset, "price_date": date_str, "status": "review_only"}
            if len(asset_rows) != 1:
                missing.append({**review_row, "reason": "asset_usd_ambiguous"})
                continue
            asset_row = asset_rows[0]
            if configured_ids is not None:
                review = _asset_evidence_review(item.asset, item.price_date, asset_row, configured_ids)
                if review:
                    missing.append(review)
                    continue
            fx = cache_fx_reference(con, item.price_date, require_source=configured_ids is not None)
            if fx is None:
                missing_usd_eur += 1
                missing.append({**review_row, "reason": "usd_eur_missing"})
                continue
            try:
                price_usd = Decimal(str(asset_row["rate"]))
            except InvalidOperation:
                missing.append({**review_row, "reason": "asset_usd_rate_invalid"})
                continue
            if not price_usd.is_finite():
                missing.append({**review_row, "reason": "asset_usd_rate_invalid"})
                continue
            usd_eur = fx.rate_eur_per_usd
            if price_usd <= 0:
                missing.append({**review_row, "reason": "non_positive_rate"})
                continue
            price_eur = checked_eur_price(price_usd, usd_eur)
            if price_eur is None:
                missing.append({**review_row, "reason": "price_out_of_range"})
                continue
            importable.append(
                V1FxCacheImportRow(
                    asset=item.asset,
                    price_date=item.price_date,
                    price_usd=price_usd,
                    usd_eur=usd_eur,
                    price_eur=price_eur,
                    asset_source=str(asset_row["source"]),
                    fx_source=f"{fx.source}:{fx.source_suffix()}",
                    source_rate_date=fx.reference_date.isoformat(),
                )
            )

        return (
            importable,
            missing,
            missing_asset_usd,
            missing_usd_eur,
        )

    def _fx_exact_rows(
        self,
        con: sqlite3.Connection,
        rate_date: str,
        base_ccy: str,
        quote_ccy: str,
        *,
        has_source_day: bool,
    ) -> list[sqlite3.Row]:
        source_day = "source_rate_date" if has_source_day else "null as source_rate_date"
        return con.execute(
            f"""
            select distinct rate_date, base_ccy, quote_ccy, rate, source, {source_day}
            from fx_cache
            where rate_date = ? and base_ccy = ? and quote_ccy = ?
            limit 2
            """,
            (rate_date, base_ccy.upper(), quote_ccy.upper()),
        ).fetchall()
