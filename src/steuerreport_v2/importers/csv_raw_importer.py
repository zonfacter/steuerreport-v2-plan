from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path

from steuerreport_v2.contracts.imports import (
    CsvImportPreview,
    ImportBatch,
    ImportBatchCreate,
    RawObjectCreate,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.derivative_cash import (
    BITGET_DERIVATIVE_ACTIONS,
    BITGET_NEUTRAL_ACTIONS,
    bitget_native_futures_financial_row,
    bitget_usdt_liquidation_fee_evidenced,
)
from steuerreport_v2.domain.import_context import (
    BITGET_PRODUCT_SCOPES,
    bind_bitget_account_context,
    bitget_import_context,
    bitget_market_symbol,
    bitget_scoped_account,
)
from steuerreport_v2.importers.bitget_account_overlap import bitget_overlap_reason
from steuerreport_v2.importers.bitget_csv import dict_reader as bitget_dict_reader
from steuerreport_v2.importers.bitget_products import bitget_filename_scope_error, bitget_margin_financial_row
from steuerreport_v2.importers.bitget_support import (
    is_support_execution, is_support_reference, is_support_spot, spot_execution, spot_posting,
)
from steuerreport_v2.importers.bitget_trade_evidence import (
    apply_bitget_trade_evidence_columns,
    is_bitget_order_detail,
    is_bitget_order_history,
    is_bitget_spot_financial,
    normalized_bitget_row,
)
from steuerreport_v2.importers.binance_spot_lock import BINANCE_SPOT_IMPORT_LOCK
from steuerreport_v2.importers.csv_numbers import (
    PIONEX_EXECUTION_COLUMNS,
    CsvNumberError,
    csv_decimal,
    csv_number_errors,
    helium_number_text,
)
from steuerreport_v2.importers.source_profiles import (
    inspect_profile_columns,
    normalize_column_name,
    profile_for_source,
)


class CsvDictReader(csv.DictReader):
    """Ein ungeschütztes Dezimalkomma darf keine Spalten verschieben."""

    @staticmethod
    def check_extra_fields(extra: list[str], line: int) -> None:
        if any(value.strip() for value in extra):
            raise CsvNumberError(
                f"CSV-Zeile {line} enthält zusätzliche Felder. "
                "Bitte Spaltentrenner prüfen und Zahlen mit Dezimalkomma in Anführungszeichen setzen."
            )

    def __next__(self) -> dict[str, str | None]:
        row = super().__next__()
        self.check_extra_fields(row.pop(None, []), self.reader.line_num)
        return row


class CsvRawImporter:
    def __init__(self, store: DuckDbStore) -> None:
        self.store = store

    @staticmethod
    def canonical_source(source: str) -> str:
        return "bitget" if source.strip().lower() == "bitget" else source

    def import_text(
        self, source: str, filename: str, content: str,
        connection_id: str | None = None, mexc=None,
        import_context: dict[str, str] | None = None,
    ) -> ImportBatch:
        if source.strip().lower() == "mexc":
            from steuerreport_v2.importers.mexc_native import MexcNativeImporter
            return MexcNativeImporter(self.store).import_file(filename, content.encode("utf-8"), mexc=mexc)
        file_hash = self.hash_text(content)
        reader = self._dict_reader(content, source)
        if source.strip().lower() == "bitget":
            reader = list(reader)
        return self.import_rows(
            source=source,
            filename=filename,
            file_hash=file_hash,
            rows=reader,
            connection_id=connection_id,
            import_context=import_context,
        )

    def import_rows(
        self,
        source: str,
        filename: str,
        file_hash: str,
        rows: Iterable[dict[str, object]],
        connection_id: str | None = None,
        import_context: dict[str, str] | None = None,
        allow_binance_history_overlap: bool = False,
    ) -> ImportBatch:
        source = self.canonical_source(source)
        if source.strip().lower() == "crypto_com_receipts":
            raise ValueError("Crypto.com benötigt das geprüfte Belegpaket.")
        if source.strip().lower() == "binance":
            with BINANCE_SPOT_IMPORT_LOCK:
                return self._import_rows_locked(
                    source, filename, file_hash, rows, connection_id, import_context,
                    allow_binance_history_overlap,
                )
        if source == "bitget":
            with self.store.exclusive_access():
                return self._import_rows_locked(
                    source, filename, file_hash, rows, connection_id, import_context,
                    allow_binance_history_overlap,
                )
        return self._import_rows_locked(
            source, filename, file_hash, rows, connection_id, import_context,
            allow_binance_history_overlap,
        )

    def _import_rows_locked(
        self,
        source: str,
        filename: str,
        file_hash: str,
        rows: Iterable[dict[str, object]],
        connection_id: str | None,
        import_context: dict[str, str] | None,
        allow_binance_history_overlap: bool,
    ) -> ImportBatch:
        import_context = self.file_import_context(source, connection_id, import_context)
        if source == "bitget" and (product_error := bitget_filename_scope_error(filename, import_context)):
            raise ValueError(product_error)
        existing = self.store.get_import_batch_by_file_hash(source, file_hash, connection_id)
        if source.strip().lower() == "mexc":
            raise ValueError("MEXC benoetigt den nativen Dateiimport mit Konto-/Exportartzuordnung.")
        if existing is not None:
            if source.strip().lower() == "bitget" and (
                str(existing.connection_id or "") != str(connection_id or "")
                or not self.same_bitget_import_context(existing.import_context, import_context)
            ):
                raise ValueError("duplicate_import_scope_mismatch")
            return existing
        if (source.strip().lower() == "binance" and not allow_binance_history_overlap
                and self._has_binance_spot_history(connection_id)):
            raise ValueError("binance_spot_history_requires_guided_import")

        validate_row = None
        if import_context.get("timezone_basis") == "operator_selected":
            validate_row = self._bitget_row_validator(source, import_context)
        payloads = []
        scoped_rows: list[dict[str, str | None]] = []
        binance_rows: list[tuple[int, dict[str, str | None]]] = []
        scoped_bitget = source == "bitget" and bitget_scoped_account(connection_id, import_context) is not None
        check_overlap = scoped_bitget and import_context.get("timezone_basis") != "source_explicit_utc"
        scoped_binance_csv = self._bound_binance_csv(source, filename, connection_id)
        for row_number, row in enumerate(rows, start=1):
            errors = csv_number_errors(source, row, row_number)
            if errors:
                raise CsvNumberError(" ".join(errors))
            if self._is_ignorable_row(source, row):
                continue
            raw_row = self._stringify_row(row)
            if source == "bitget" and not scoped_bitget and self._bitget_browser_source_needs_account(raw_row):
                raise ValueError("bitget_native_evidence_requires_scoped_account")
            if validate_row is not None:
                reasons = validate_row(raw_row, row_number)
                if reasons:
                    raise ValueError("; ".join(reasons))
            if check_overlap:
                scoped_rows.append(raw_row)
            if scoped_binance_csv:
                binance_rows.append((row_number, raw_row))
            payloads.append(RawObjectCreate(
                row_number=row_number,
                payload_json=json.dumps(raw_row, ensure_ascii=False, sort_keys=True),
            ))

        batch_create = ImportBatchCreate(
            source=source, filename=filename, file_hash=file_hash,
            connection_id=connection_id, import_context=import_context,
        )
        if check_overlap:
            reason = bitget_overlap_reason(self.store, scoped_rows, connection_id, import_context)
            if reason:
                raise ValueError(reason)
        if scoped_binance_csv:
            reason = self._binance_csv_overlap_reason(binance_rows, filename, connection_id)
            if reason:
                raise ValueError(reason)
        if scoped_bitget or scoped_binance_csv:
            return self.store.create_import_batch_with_raw(batch_create, payloads)

        batch = self.store.create_import_batch(batch_create)
        self.store.add_raw_objects(batch.batch_id, payloads)
        updated = self.store.get_import_batch(batch.batch_id)
        if updated is None:
            raise RuntimeError("import batch disappeared during CSV import")
        return updated

    @staticmethod
    def _bound_binance_csv(source: str, filename: str, connection_id: str | None) -> bool:
        return bool(connection_id) and source.strip().lower() == "binance" and Path(filename).suffix.casefold() == ".csv"

    def _binance_csv_overlap_reason(
        self, rows: Iterable[tuple[int, dict[str, str | None]]], filename: str, connection_id: str | None,
    ) -> str | None:
        if connection_id is None:
            return None
        from steuerreport_v2.domain.binance_spot_matches import BinanceSpotHistoryMatchService

        return BinanceSpotHistoryMatchService(self.store).csv_overlap_reason(
            rows, connection_id=connection_id, filename=filename,
        )

    def _has_binance_spot_history(self, connection_id: str | None) -> bool:
        where = (
            "lower(b.source)='binance' and "
            "coalesce(json_extract_string(try_cast(r.payload_json as json), '$.history_scope_identity'), '')<>''"
        )
        params: list[object] = []
        if connection_id is not None:
            where += " and b.connection_id=?"
            params.append(connection_id)
        with self.store.connect() as con:
            payloads = con.execute(
                f"""select r.payload_json from raw_objects r
                    join raw_import_batches b using(batch_id) where {where}""",
                params,
            ).fetchall()
        for (payload_json,) in payloads:
            raw = json.loads(payload_json)
            record = raw.get("raw_history_record")
            if isinstance(record, str):
                try:
                    record = json.loads(record)
                except json.JSONDecodeError:
                    continue
            if isinstance(record, dict) and record.get("endpoint") == "/api/v3/myTrades":
                return True
        return False

    def preview_text(
        self,
        source: str,
        filename: str,
        content: str,
        sample_limit: int = 5,
        connection_id: str | None = None,
        mexc=None,
        import_context: dict[str, str] | None = None,
        allow_legacy_bitget_context: bool = True,
    ) -> CsvImportPreview:
        source = self.canonical_source(source)
        if source.strip().lower() == "mexc":
            from steuerreport_v2.importers.mexc_native import MexcNativeImporter
            return MexcNativeImporter(self.store).prepare(filename, content.encode("utf-8"), mexc=mexc)[0]
        reader = self._dict_reader(content, source)
        columns = list(reader.fieldnames or [])
        profile = profile_for_source(source)
        matched, missing = inspect_profile_columns(profile, columns)
        file_hash = self.hash_text(content)
        duplicate = self.store.get_import_batch_by_file_hash(source, file_hash, connection_id)
        import_context = self.file_import_context(source, connection_id, import_context, allow_legacy_bitget_context)
        if source == "bitget":
            matched, missing = apply_bitget_trade_evidence_columns(columns, matched, missing, import_context)
        sample_rows: list[dict[str, str | None]] = []
        product_error = bitget_filename_scope_error(filename, import_context) if source == "bitget" else None
        blocking_reasons = [product_error] if product_error else []
        if (source == "bitget" and not product_error
                and (scope_error := self._bitget_preview_scope_error(columns, connection_id, import_context))):
            blocking_reasons.append(scope_error)
        validate_row = None if product_error else self._bitget_row_validator(source, import_context)
        scoped_rows: list[dict[str, str | None]] = []
        binance_rows: list[tuple[int, dict[str, str | None]]] = []
        check_overlap = (
            source == "bitget" and duplicate is None and not product_error
            and bitget_scoped_account(connection_id, import_context) is not None
        )
        check_binance_overlap = duplicate is None and self._bound_binance_csv(source, filename, connection_id)
        row_count = 0
        for row in reader:
            row_count += 1
            blocking_reasons.extend(csv_number_errors(source, row, row_count))
            if validate_row is not None:
                blocking_reasons.extend(validate_row(row, row_count))
            if len(sample_rows) < sample_limit:
                sample_rows.append(dict(row))
            if check_overlap and not self._is_ignorable_row(source, row):
                scoped_rows.append(self._stringify_row(row))
            if check_binance_overlap and not self._is_ignorable_row(source, row):
                binance_rows.append((row_count, self._stringify_row(row)))
        if scoped_rows and not blocking_reasons:
            reason = bitget_overlap_reason(self.store, scoped_rows, connection_id, import_context)
            if reason:
                blocking_reasons.append(reason)
        if binance_rows and (reason := self._binance_csv_overlap_reason(binance_rows, filename, connection_id)):
            blocking_reasons.append(reason)
        return CsvImportPreview(
            source=source,
            filename=filename,
            profile_label=profile.label,
            file_format="csv",
            sheet_name=None,
            sheet_names=[],
            row_count=row_count,
            columns=columns,
            matched_columns=matched,
            missing_required_groups=missing,
            blocking_reasons=blocking_reasons,
            sample_rows=sample_rows,
            can_import=len(missing) == 0 and row_count > 0 and not blocking_reasons,
            duplicate_batch_id=duplicate.batch_id if duplicate is not None else None,
            duplicate_batch_connection_id=duplicate.connection_id if duplicate is not None else None,
            connection_id=connection_id,
            import_context=import_context,
            duplicate_batch_import_context=(
                duplicate.import_context if duplicate is not None else None
            ),
            file_sha256=file_hash,
            import_fingerprint=file_hash,
        )

    @staticmethod
    def file_import_context(
        source: str,
        connection_id: str | None,
        import_context: dict[str, str] | None,
        allow_legacy_bitget_context: bool = True,
    ) -> dict[str, str]:
        context = dict(import_context or {})
        if source != "bitget":
            return context
        if not context and allow_legacy_bitget_context:
            context = bitget_import_context(
                export_timezone=None, product_scope=None, margin_pair=None,
                allow_legacy_defaults=True,
            )
        return bind_bitget_account_context(connection_id, context)

    @staticmethod
    def same_bitget_import_context(existing: dict[str, str], incoming: dict[str, str]) -> bool:
        # A byte-identical legacy batch is not converted into a new account by
        # importing it again. Its time and product selection must still match.
        def comparable(context: dict[str, str]) -> dict[str, str]:
            return {
                key: bitget_market_symbol(value) if key == "margin_pair" else value
                for key, value in context.items() if key != "account_scope_version"
            }

        return comparable(existing) == comparable(incoming)

    def hash_text(self, content: str) -> str:
        return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _bitget_browser_source_needs_account(row: dict[str, object]) -> bool:
        normalized = normalized_bitget_row(row)
        return (
            is_bitget_order_detail(normalized) or is_bitget_order_history(normalized)
            or is_bitget_spot_financial(normalized) or bitget_margin_financial_row(normalized)
            or is_support_spot(normalized) or is_support_execution(normalized) or is_support_reference(normalized)
        )

    @classmethod
    def _bitget_preview_scope_error(
        cls, columns: list[str], connection_id: str | None, import_context: dict[str, str],
    ) -> str | None:
        if (bitget_scoped_account(connection_id, import_context) is None
                and cls._bitget_browser_source_needs_account(dict.fromkeys(columns, ""))):
            return "Bitget-Webexport benötigt ein ausgewähltes Konto und den passenden Produktbereich."
        return None

    def _bitget_row_validator(self, source: str, import_context: dict[str, str] | None):
        timezone_name = (import_context or {}).get("export_timezone")
        if source.strip().lower() != "bitget" or not timezone_name:
            return None
        from steuerreport_v2.domain.import_context import timezone_from_name
        from steuerreport_v2.importers.raw_normalizer import RawNormalizer

        default_timezone = timezone_from_name(timezone_name)
        normalizer = RawNormalizer(self.store)
        profile = profile_for_source(source)

        def validate(row: dict[str, str | None], row_number: int) -> list[str]:
            if self._is_ignorable_row("bitget", row):
                return []
            normalized = {normalizer._normalize_key(key): value for key, value in row.items()}
            time_value = normalizer._first_value(normalized, list(profile.time_columns))
            if not time_value:
                return [f"Zeile {row_number}: Zeitstempel fehlt oder ist leer."]
            try:
                parsed = normalizer._parse_event_datetime_for_row(
                    str(time_value), profile, row, default_timezone=default_timezone,
                )
                header_timezone = normalizer._timezone_from_column_names(row)
                if header_timezone:
                    text = str(time_value).strip().replace("\xa0", " ").replace("Z", "+00:00").replace(" at ", " ")
                    for suffix in (" UTC", " GMT"):
                        if text.endswith(suffix):
                            text = text.removesuffix(suffix) + "+00:00"
                    try:
                        explicit = datetime.fromisoformat(text).utcoffset()
                    except ValueError:
                        explicit = None
                    if explicit is not None and explicit != header_timezone.utcoffset(None):
                        return [f"Zeile {row_number}: UTC-Offset im Zeitwert widerspricht dem Spaltenkopf; Originalexport pruefen."]
                    if explicit is None and import_context.get("timezone_basis") == "operator_selected":
                        selected = normalizer._parse_event_datetime(
                            str(time_value), profile, default_timezone=default_timezone,
                        )
                        if selected != parsed:
                            return [f"Zeile {row_number}: UTC-Offset im Spaltenkopf widerspricht der ausgewaehlten Exportzeitzone; Originalexport pruefen."]
            except (ValueError, OverflowError, TypeError) as exc:
                reason = str(exc)
                if reason == "bitget_local_time_is_ambiguous_in_selected_timezone":
                    return [f"Zeile {row_number}: lokale Uhrzeit ist in der ausgewaehlten Zeitzone mehrdeutig; Export mit Offset waehlen."]
                if reason == "bitget_local_time_does_not_exist_in_selected_timezone":
                    return [f"Zeile {row_number}: lokale Uhrzeit existiert in der ausgewaehlten Zeitzone nicht; Export mit Offset waehlen."]
                return [f"Zeile {row_number}: Zeitstempel ist ungueltig oder fuer die ausgewaehlte Zeitzone nicht interpretierbar."]
            scope = import_context.get("product_scope")
            if import_context.get("account_scope_version") == "1":
                if is_support_reference(normalized):
                    return [f"Zeile {row_number}: Dieser Bitget-Beleg dient nur zum Abgleich. Finanzbuch auswählen."]
                if is_support_spot(normalized) or is_support_execution(normalized):
                    if scope != "spot":
                        return [f"Zeile {row_number}: Das Bitget-Finanzbuch erfordert ein Spot-Konto."]
                    try:
                        if is_support_execution(normalized):
                            spot_execution(normalized)
                        else:
                            spot_posting(normalized)
                    except ValueError as exc:
                        return [f"Zeile {row_number}: {exc}"]
                    return []
                if scope != "spot" and (is_bitget_spot_financial(normalized) or is_bitget_order_detail(normalized)):
                    return [f"Zeile {row_number}: Der Spot-Beleg widerspricht dem ausgewaehlten Bitget-Produktscope."]
                if is_bitget_order_history(normalized) and scope not in {"spot", "cross_margin", "isolated_margin"}:
                    return [f"Zeile {row_number}: Die Orderübersicht passt nicht zum ausgewählten Bitget-Produktbereich."]
            if scope not in BITGET_PRODUCT_SCOPES:
                return []
            margin_financial = bitget_margin_financial_row(normalized)
            if margin_financial and scope not in {"cross_margin", "isolated_margin"}:
                return [f"Zeile {row_number}: Der Margin-Finanzbeleg widerspricht dem ausgewaehlten Bitget-Konto."]
            if scope == "isolated_margin":
                pair = normalizer._first_value(normalized, ["trading pair", "pair", "symbol"])
                selected_pair = import_context.get("margin_pair")
                if pair and selected_pair and bitget_market_symbol(pair) != bitget_market_symbol(selected_pair):
                    return [f"Zeile {row_number}: Handelspaar widerspricht dem ausgewaehlten Isolated-Margin-Konto."]
            action = (normalizer._first_value(normalized, list(profile.type_columns)) or "").strip().lower()
            native_futures = bitget_native_futures_financial_row(normalized)
            legacy_futures = (
                action in BITGET_DERIVATIVE_ACTIONS
                and bool(str(normalized.get("trading pair") or "").strip())
                and any(str(normalized.get(column) or "").strip() for column in (
                    "surplus/deduction (after fee)", "surplus/deduction (before fee)",
                ))
            )
            if (native_futures or legacy_futures) and scope != "usdt_futures":
                return [f"Zeile {row_number}: Der Futures-Beleg widerspricht dem ausgewaehlten Bitget-Produktscope."]
            settlement_coin = str(normalized.get("coin") or "").strip().upper()
            if native_futures and settlement_coin and settlement_coin != "USDT":
                return [f"Zeile {row_number}: Die Abrechnungswaehrung widerspricht USDT-M. Coin-M- und USDC-M-Exporte werden nicht unterstuetzt."]
            fee_raw = normalizer._first_value(normalized, list(profile.fee_quantity_columns))
            if fee_raw is None:
                return []
            fee = normalizer._decimal_or_none(fee_raw)
            label = "Margin-Gebuehr" if scope in {"cross_margin", "isolated_margin"} else "Bitget-Gebuehr"
            if fee is None or not fee.is_finite():
                return [f"Zeile {row_number}: {label}eintrag ist nicht als Zahl interpretierbar; Originalbeleg pruefen."]
            if scope == "cross_margin" and import_context.get("account_scope_version") == "1" and margin_financial:
                return []  # Only raw evidence is preserved, independently of any fee-currency assumption.
            if scope == "spot" and import_context.get("account_scope_version") == "1" and is_bitget_spot_financial(normalized):
                # Die Währung wird erst bei eindeutig belegter Saldenänderung
                # in den Bestand übernommen. Andernfalls bleibt die Gebühr offen.
                return []
            fee_asset = normalizer._first_value(normalized, list(profile.fee_asset_columns))
            if (
                scope == "spot" and import_context.get("account_scope_version") == "1"
                and is_bitget_order_detail(normalized)
            ):
                fee_asset = fee_asset or normalizer._first_value(normalized, ["fee coin", "fee currency"])
            if fee == 0 or (fee_asset and fee_asset.strip()):
                return []
            if scope == "usdt_futures":
                event_asset = (normalizer._first_value(normalized, list(profile.asset_columns)) or "").strip().upper()
                native_fee_evidenced = native_futures and (
                    action in BITGET_DERIVATIVE_ACTIONS | BITGET_NEUTRAL_ACTIONS
                    or bitget_usdt_liquidation_fee_evidenced(normalized)
                )
                if settlement_coin == event_asset and settlement_coin and (native_fee_evidenced or legacy_futures):
                    return []
            return [f"Zeile {row_number}: {label} ohne belegte Gebuehrenwaehrung; Originalbeleg und separates Gebuehrenkonto pruefen."]

        return validate

    @classmethod
    def _dict_reader(cls, content: str, source: str | None = None) -> csv.DictReader:
        dialect = cls._dialect_for_text(content)
        if source is not None and source.strip().lower() == "bitget":
            return bitget_dict_reader(content, dialect)
        return CsvDictReader(
            StringIO(content),
            dialect=dialect,
            skipinitialspace=True,
        )

    @staticmethod
    def _dialect_for_text(content: str) -> csv.Dialect:
        sample = content[:4096]
        first_line = next((line for line in sample.splitlines() if line.strip()), "")
        if first_line.count(";") > first_line.count(","):
            class SemicolonDialect(csv.excel):
                delimiter = ";"

            return SemicolonDialect
        try:
            return csv.Sniffer().sniff(sample, delimiters=",;")
        except csv.Error:
            return csv.excel

    def _stringify_row(self, row: dict[str, object]) -> dict[str, str | None]:
        result: dict[str, str | None] = {}
        for key, value in row.items():
            if value is None:
                result[str(key)] = None
            else:
                result[str(key)] = str(value)
        return result

    def _is_ignorable_row(self, source: str, row: dict[str, object]) -> bool:
        values = {normalize_column_name(str(key)): value for key, value in row.items()}
        if not self._has_any_value(values):
            return True
        if (
            source == "pionex"
            and str(values.get("state") or "").strip().upper() == "CANCELED"
            and not self._pionex_row_has_execution(values)
        ):
            return True
        if not self._has_any_value(
            {
                key: value
                for key, value in values.items()
                if key
                in {
                    "time",
                    "time iso",
                    "date",
                    "timestamp",
                    "timestamp utc",
                    "utc time",
                    "date(utc+0)",
                    "period start (utc)",
                }
            }
        ) and not self._has_any_value(
            {
                key: value
                for key, value in values.items()
                if key
                in {
                    "amount",
                    "rewards",
                    "principal",
                    "amount usdt",
                    "quantity",
                    "change",
                    "received quantity",
                    "buy amount",
                    "surplus/deduction (after fee)",
                    "surplus/deduction (before fee)",
                    "incoming amount",
                    "outgoing amount",
                    "fee amount (optional)",
                    "hnt amount",
                    "iot amount",
                    "iot tokens",
                    "mobile amount",
                    "mobile tokens",
                }
            }
        ):
            profile = profile_for_source(source)
            if not any(
                values.get(normalize_column_name(key)) not in (None, "")
                for key in (*profile.time_columns, *profile.quantity_columns)
            ):
                return True
        if source.strip().lower() != "helium":
            return False
        helium_amounts = [
            values.get("hnt amount"),
            values.get("iot amount"),
            values.get("mobile amount"),
            values.get("iot tokens"),
            values.get("mobile tokens"),
            values.get("mining rewards hnt"),
            values.get("mining rewards iot"),
            values.get("mining rewards mobile"),
        ]
        if any(value is not None for value in helium_amounts):
            return all(
                self._decimal_or_zero(helium_number_text(value) if isinstance(value, str) else value) == 0
                for value in helium_amounts
            )
        return False

    def _has_any_value(self, values: dict[str, object]) -> bool:
        return any(value not in (None, "") for value in values.values())

    def _decimal_or_zero(self, value: object) -> Decimal:
        if value in (None, ""):
            return Decimal("0")
        number = csv_decimal(value)
        if number is None:
            raise CsvNumberError("Ungültige Menge im Quelldokument.")
        return number

    def _pionex_row_has_execution(self, values: dict[str, object]) -> bool:
        return any(
            self._decimal_or_zero(values.get(key)) != 0
            for key in PIONEX_EXECUTION_COLUMNS
        )
