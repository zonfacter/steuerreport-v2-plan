"""Abgrenzung von Helium-Ausschüttungen vor dem historischen Mengenvergleich."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import json
from typing import Literal

from steuerreport_v2.contracts.review import ReviewIssue
from steuerreport_v2.domain.solana_receipts import receipt_transaction
from steuerreport_v2.domain.tax_time import event_reporting_year_sql, reporting_tax_year
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


# Öffentliche Programme aus https://docs.helium.com/network-data/solana-data/
_LAZY = "1azyuavdMyvsivtNxPoz6SucD18eDHeXzFCUPq5XU7w"
_SUB_DAOS = "hdaoVTCqhfHHo75XdAMxBKdUqvq1i5bF23sisBqVgGR"
_MINTS = {
    "HNT": "hntyVP6YFm1Hg25TN9WGLqM12b8TQmcknKrdu1oxWux",
    "IOT": "iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns",
    "MOBILE": "mb1eu7TzEc71KxDpsmsKoucSSuuoGLv1drys1oP2jh6",
}
_DISTRIBUTIONS = {"DistributeCompressionRewardsV0", "DistributeRewardsV0"}
_OLD_LOGS = {"SetCurrentRewardsV0", "SetCurrentRewardsWrapperV0", "SetCurrentRewardsWrapperV1"}
_DELEGATIONS = {"ClaimRewardsV0", "ClaimRewardsV1"}
ClaimSource = Literal["hotspot", "delegation", "legacy", "unknown"]


def _fields(value: object) -> set[str]:
    parts = value.split("|") if isinstance(value, str) else value
    if not isinstance(parts, list) or not all(isinstance(s, str) and s.strip() for s in parts):
        return set()
    return {s.strip() for s in parts}


def _instructions(messages: object) -> set[str]:
    if not isinstance(messages, list) or not all(isinstance(s, str) for s in messages):
        return set()
    prefix = "Program log: Instruction: "
    return {line[len(prefix):] for line in messages if line.startswith(prefix)}


def _archived_instructions(logs: object) -> set[str]:
    if isinstance(logs, str) and len(logs) <= 64_000:
        # Das CSV-Zwischenformat speicherte Listen teils als Text.
        logs = ast.literal_eval(logs)
    return _instructions(logs)


def _program_kind(programs: set[str], instructions: set[str]) -> ClaimSource:
    delegated = bool(instructions & _DELEGATIONS)
    distributed = bool(instructions & _DISTRIBUTIONS)
    if _SUB_DAOS in programs or delegated:
        if _SUB_DAOS in programs and delegated and _LAZY not in programs and not distributed:
            return "delegation"
        return "unknown"
    if _LAZY in programs and distributed:
        return "hotspot"
    return "unknown"


def _successful_instruction(tx: dict) -> ClaimSource:
    message = tx["transaction"]["message"]
    programs = {
        key["pubkey"] if isinstance(key, dict) else key
        for key in message["accountKeys"]
    }
    logs = tx["meta"]["logMessages"]
    kind = _program_kind(programs, _instructions(logs))
    if kind == "unknown":
        return "unknown"
    expected, labels = (
        (_SUB_DAOS, _DELEGATIONS) if kind == "delegation" else (_LAZY, _DISTRIBUTIONS)
    )
    if not any(item.get("programId") == expected for item in message["instructions"]):
        return "unknown"
    # Ein anderer Programmschritt kann identisch benannte Einträge schreiben.
    stack: list[str] = []
    matches = 0
    prefix = "Program log: Instruction: "
    for line in logs:
        parts = line.split()
        if len(parts) == 4 and parts[0] == "Program" and parts[2] == "invoke":
            if parts[3] != f"[{len(stack) + 1}]":
                return "unknown"
            stack.append(parts[1])
        elif len(parts) == 3 and parts[0] == "Program" and parts[2] == "success":
            if not stack or stack.pop() != parts[1]:
                return "unknown"
        elif line.startswith(prefix) and line[len(prefix):] in labels:
            if not stack or stack[-1] != expected:
                return "unknown"
            matches += 1
    return kind if matches and not stack else "unknown"


def claim_source(
    when: datetime, asset: str, quantity: Decimal, signature: str | None,
    account: str | None, payload_json: str,
) -> ClaimSource:
    """Prüft die getrennten Belegformen. Verändert weder Betrag noch Steuerart."""
    try:
        p = json.loads(payload_json)
        mint = _MINTS.get(asset)
        if not mint or not signature or not account or not isinstance(p, dict):
            return "unknown"
        moment = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        stamp = datetime.fromisoformat(p["timestamp_utc"].replace("Z", "+00:00"))
        if (
            stamp.tzinfo is None or stamp != moment or p["tx_id"] != signature
            or p["wallet_address"] != account or p["side"] != "in"
            or not quantity.is_finite() or quantity <= 0 or Decimal(str(p["quantity"])) != quantity
            or p["event_type"] not in ("reward", "token_transfer")
            or any(p.get(key) not in (None, "", mint) for key in ("asset_address", "mint_address", "mint"))
            or "reward_instruction_logs" in p or "reward_instruction_detected" in p
        ):
            return "unknown"
        if "raw_row" in p or "raw_transaction" in p or "history_mapper_version" in p:
            if p.get("asset") not in (asset, mint, mint.upper()):
                return "unknown"
            if any(k in p for k in ("program_ids", "instruction_labels", "logMessages")):
                return "unknown"
            tx = receipt_transaction(p)
            if (
                not isinstance(tx["transaction"]["signatures"], list)
                or tx["transaction"]["signatures"][0] != signature
                or datetime.fromtimestamp(tx["blockTime"], timezone.utc) != moment
                or tx["meta"]["err"] is not None
            ):
                return "unknown"
            rows = transaction_rows(account, signature, tx, {mint: asset})
            legs = [r for r in rows if r.get("mint")]
            if (
                len(legs) != 1 or legs[0]["mint"] != mint or legs[0]["side"] != "in"
                or Decimal(legs[0]["quantity"]) != quantity
            ):
                return "unknown"
            return _successful_instruction(tx)
        if p.get("asset") != asset:
            return "unknown"
        if "program_ids" in p or "instruction_labels" in p:
            if "logMessages" in p:
                return "unknown"
            return _program_kind(_fields(p.get("program_ids")), _fields(p.get("instruction_labels")))
        # Alte Exporte ohne RPC-Detail. Die vorhandene Ausnahme bleibt auf
        # diese Eingabeform beschränkt. Keine Ableitung allein aus der Summe.
        if p.get("event_type") != "token_transfer":
            return "unknown"
        if "logMessages" in p:
            labels = _archived_instructions(p["logMessages"])
            if labels & _DELEGATIONS:
                return "unknown"
            return "legacy" if labels & (_OLD_LOGS | _DISTRIBUTIONS) else "unknown"
        if moment.year == 2024 and p.get("defi_label") == "staking" and asset in {"IOT", "MOBILE"}:
            return "legacy"
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, ArithmeticError,
            SyntaxError, RecursionError, OSError):
        return "unknown"
    return "unknown"


def legacy_hotspot_candidate(
    when: datetime, asset: str, quantity: Decimal, signature: str | None,
    account: str | None, payload_json: str,
) -> bool:
    return claim_source(when, asset, quantity, signature, account, payload_json) in {"hotspot", "legacy"}


def _logged_distribution(payload: str) -> bool:
    """Ein alter Protokollauszug darf nur einen Prüfhinweis begründen."""
    try:
        p = json.loads(payload)
        if str(p["reward_instruction_detected"]).lower() != "true":
            return False
        labels = _archived_instructions(p["reward_instruction_logs"])
        return bool(labels & _DISTRIBUTIONS) and not labels & _DELEGATIONS
    except (AttributeError, KeyError, TypeError, ValueError, SyntaxError, RecursionError):
        return False


def _amount(n: Decimal) -> str:
    return format(n.normalize(), "f").replace(".", ",")


def mining_claim_overlaps(con) -> list[ReviewIssue]:
    """Aktive Mining- und RPC-Erträge bündeln. Kein Eingriff in Salden oder Freigaben."""
    mining: dict[tuple[int, str], Decimal] = defaultdict(Decimal)
    # Dieselbe Regel wie im Jahresbericht. Ein dokumentiertes Monatsende
    # bleibt im Quelljahr, ein echter Zeitstempel folgt Europe/Berlin.
    for year, asset, qty in con.execute(f"""
        select {event_reporting_year_sql("e", "r")}, e.asset, sum(e.quantity)
        from canonical_events e left join raw_objects r using (raw_object_id)
        where e.source='helium' and e.event_type='mining'
          and e.asset in ('HNT','MOBILE','IOT') and e.quantity>0
        group by 1, 2
    """).fetchall():
        mining[year, asset] = qty
    if not mining:
        return []
    claims: dict[tuple[int, str], list[Decimal]] = defaultdict(list)
    for when, asset, qty, signature, account, payload in con.execute("""
        select e.event_time, e.asset, e.quantity, e.tx_id, coalesce(nullif(e.account,''), e.wallet),
               r.payload_json
        from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and e.event_type='reward'
          and e.asset in ('HNT','MOBILE','IOT') and e.quantity>0
    """).fetchall():
        key = reporting_tax_year(when), asset
        if key not in mining:
            continue
        if (
            legacy_hotspot_candidate(when, asset, qty, signature, account, payload)
            or _logged_distribution(payload)
        ):
            claims[key].append(qty)
    result = []
    for (year, asset), amounts in sorted(claims.items()):
        result.append(ReviewIssue(
            code="helium_mining_claim_overlap",
            severity="medium",
            scope=f"helium:claims:asset:{asset}:year:{year}",
            tax_year=year,
            blocks_export=False,
            message=(
                f"{year} stehen {_amount(mining[year, asset])} {asset} aus Mining neben "
                f"{len(amounts)} Hotspot-Auszahlungen mit {_amount(sum(amounts, Decimal(0)))} {asset}. "
                "Beide sind als Ertrag erfasst. Vor einer Umbuchung je Hotspot den Abrechnungszeitraum "
                "und die Auszahlungsbelege abgleichen. Die Mengen dürfen nicht pauschal verrechnet werden."
            ),
        ))
    return result


def apply_direct_delegations(store) -> None:
    """Nur direkt nachgewiesene Sub-DAO-Erträge aus dem aktuellen Mapper übernehmen."""
    with store.connect() as con:
        rows = con.execute("""
            select e.event_id,e.event_time,e.asset,e.quantity,e.tx_id,
                   coalesce(nullif(e.account,''),e.wallet),r.payload_json
            from canonical_events e join raw_objects r using (raw_object_id)
            where e.source='solana_rpc' and e.event_type='transfer' and e.quantity>0
              and e.asset in ('HNT','MOBILE','IOT') and e.quote_asset is null and e.quote_quantity is null
              and e.fee_quantity is null and contains(r.payload_json,'ClaimRewards')
              and contains(r.payload_json,'raw_transaction')
              and not exists (select 1 from ai_correction_overrides o where o.kind='event' and o.target_id=e.event_id)
        """).fetchall()
        counts = Counter((row[4], row[5]) for row in rows)
        eligible = [
            eid for eid, when, asset, qty, signature, wallet, raw in rows
            if counts[signature, wallet] == 1
            and claim_source(when, asset, qty, signature, wallet, raw) == "delegation"
        ]
        if eligible:
            con.execute("""
                update canonical_events set event_type='reward'
                where source='solana_rpc' and event_type='transfer'
                  and event_id in (select unnest(?::varchar[]))
            """, [eligible])


def pending_delegations(con) -> list[ReviewIssue]:
    """Alte Übernahmen erkennbar halten, bis der Anwender die Rohbelege neu verarbeitet."""
    counts: dict[tuple[int, str], int] = defaultdict(int)
    for when, asset, qty, signature, wallet, payload in con.execute("""
        select e.event_time,e.asset,e.quantity,e.tx_id,coalesce(nullif(e.account,''),e.wallet),r.payload_json
        from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and e.quote_asset is null and e.quote_quantity is null
          and (
            (e.confidence=0.85 and year(e.event_time)=2024 and e.asset in ('IOT','MOBILE')
              and e.event_type='transfer' and e.quantity>0)
            or (e.confidence=0.85 and year(e.event_time)=2025 and e.asset='HNT'
              and e.event_type='unknown' and e.quantity=0)
            or (e.event_type='transfer' and e.quantity>0 and e.fee_quantity is null
              and e.asset in ('IOT','MOBILE','HNT') and contains(r.payload_json,'raw_transaction'))
          )
          and contains(r.payload_json, 'ClaimRewards')
          and not exists (select 1 from ai_correction_overrides o where o.kind='event' and o.target_id=e.event_id)
    """).fetchall():
        try:
            original = Decimal(str(json.loads(payload)["quantity"]))
        except (ArithmeticError, KeyError, TypeError, ValueError, RecursionError):
            continue
        if original.is_finite() and (not qty or original == qty) and (
            claim_source(when, asset, original, signature, wallet, payload) == "delegation"
        ):
            counts[reporting_tax_year(when), asset] += 1
    return [
        ReviewIssue(
            code="helium_delegation_rebuild_pending", severity="high", blocks_export=False,
            scope=f"helium:delegations:asset:{asset}:year:{year}", tax_year=year,
            message=(
                f"{year} sind {count} Delegationszahlungen in {asset} im Altstand noch ohne eigenen Ertrag. "
                "Im Dashboard unter „Technische Prüfdetails“ die bestehenden Daten neu berechnen "
                "und anschließend die Jahreswerte und FIFO-Lose vergleichen."
            ),
        )
        for (year, asset), count in sorted(counts.items())
    ]
