"""Vollständig zurückgezahlte SPL-Reservierungen bei Jupiter-Limitaufträgen.

Die Rückgabe erzeugt keinen zweiten Zugang. Teilfüllungen benötigen eigene
Handelsgegenbeine. Ein bloßer Betragsvergleich reicht dafür nicht.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json

from steuerreport_v2.contracts.review import ReviewIssue
from steuerreport_v2.domain.solana_receipts import decode_base58, receipt_transaction
from steuerreport_v2.domain.tax_time import reporting_tax_year
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


_V1 = "jupoNjAxXgZ4rjzxzPMP4oxduvQsQtZzyknqvzYNrNu"
_V2 = "j1o2qRpjcyUwEvwtcfhEQefh773ZgjxcVRry7LDqg5X"
_WRAPPED_SOL = "So11111111111111111111111111111111111111112"
_INIT = "initialize_order"
_CANCEL = "cancel_order"
_EXPIRED = "cancel_expired_order"
_NAMES = {_INIT: "InitializeOrder", _CANCEL: "CancelOrder", _EXPIRED: "CancelExpiredOrder"}
_TAGS = {sha256(("global:" + name).encode()).digest()[:8]: name for name in _NAMES}


@dataclass(frozen=True)
class _Layout:
    accounts: int
    maker: int
    order: int
    reserve: int
    token: int
    mint: int
    size: tuple[int, ...]
    amount_at: int | None = None


_LAYOUTS = {
    (_V1, _INIT): _Layout(12, 1, 2, 3, 4, 5, (25, 33), 8),
    (_V1, _CANCEL): _Layout(7, 2, 0, 1, 3, 6, (8,)),
    (_V1, _EXPIRED): _Layout(7, 2, 0, 1, 3, 6, (8,)),
    (_V2, _INIT): _Layout(15, 1, 2, 3, 4, 7, (34,), 16),
    (_V2, _CANCEL): _Layout(9, 1, 2, 3, 4, 5, (8,)),
}


@dataclass(frozen=True)
class _Leg:
    action: str
    event_id: str
    event_type: str
    timestamp: datetime
    signature: str
    program: str
    order: str
    reserve: str
    owner: str
    token_account: str
    mint: str
    asset: str
    decimals: int
    amount: int
    quantity: Decimal
    expiration: int | None


@dataclass(frozen=True)
class OrderReturn:
    deposit_event_id: str
    withdrawal_event_id: str
    asset: str
    quantity: Decimal
    wallet: str


def _complete_trace(logs: list[str], program: str, action: str) -> bool:
    """Nur die Anweisung des ausgewählten Programms akzeptieren."""
    stack = []
    matches = 0
    for entry in logs:
        parts = entry.split()
        if len(parts) == 4 and parts[0] == "Program" and parts[2] == "invoke":
            if parts[3] != f"[{len(stack) + 1}]":
                return False
            stack.append(parts[1])
        elif len(parts) == 3 and parts[0] == "Program" and parts[2] == "success":
            if not stack or stack.pop() != parts[1]:
                return False
        elif entry.startswith("Program log: Instruction: "):
            label = entry.removeprefix("Program log: Instruction: ")
            if label in _NAMES.values():
                if stack != [program] or label != _NAMES[action]:
                    return False
                matches += 1
            if label in ("FlashFillOrder", "PreFlashFillOrder", "FillOrder"):
                return False
    return matches == 1 and not stack


def _units(rows, keys, address, mint, owner):
    entries = [r for r in rows if keys[r["accountIndex"]] == address]
    if not entries:
        return None
    row, = entries
    if row["mint"] != mint or row["owner"] != owner:
        raise ValueError("Abweichende Tokenidentität")
    token = row["uiTokenAmount"]
    return int(token["amount"]), token["decimals"]


def _leg(eid, when, typ, sig, wallet, asset, qty, payload) -> _Leg | None:
    try:
        p = json.loads(payload)
        if not sig or not wallet or p.get("event_type") != "token_transfer":
            return None
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        timestamp = datetime.fromisoformat(p["timestamp_utc"].replace("Z", "+00:00"))
        tx = receipt_transaction(p)
        status = tx["meta"]
        msg = tx["transaction"]["message"]
        if (
            not isinstance(tx["transaction"]["signatures"], list) or not qty.is_finite()
            or when != timestamp or datetime.fromtimestamp(tx["blockTime"], timezone.utc) != when
            or p["tx_id"] != sig or sig != tx["transaction"]["signatures"][0]
            or wallet != p["wallet_address"] or status["err"] is not None
            or len(decode_base58(sig)) != 64 or Decimal(str(p["quantity"])) != abs(qty)
        ):
            return None
        ix, = [i for i in msg["instructions"] if i.get("programId") in (_V1, _V2)]
        program, acc, data = ix["programId"], ix["accounts"], decode_base58(ix["data"])
        action = _TAGS[data[:8]]
        shape = _LAYOUTS[program, action]
        if not isinstance(acc, list) or len(data) not in shape.size or len(acc) != shape.accounts:
            return None
        mint, owner = acc[shape.mint], acc[shape.maker]
        order, reserve, token = acc[shape.order], acc[shape.reserve], acc[shape.token]
        keys = [k["pubkey"] for k in msg["accountKeys"]]
        signers = {k["pubkey"] for k in msg["accountKeys"] if k["signer"] is True}
        relevant = {order, reserve, token, owner, mint, program}
        if (
            len(relevant) != 6 or not relevant.issubset(keys)
            or any(len(decode_base58(k)) != 32 for k in relevant)
            or owner != wallet or (action != _EXPIRED and owner not in signers)
            or mint == _WRAPPED_SOL or asset == "SOL"
            or p.get("asset") not in (mint, mint.upper(), asset)
            or (p.get("asset") == asset and p.get("asset_address") != mint
                and not (p.get("history_mapper_version") == "2" and p.get("mint") == mint))
            or p.get("asset_address") not in (None, "", mint, mint.upper())
            or any(p.get(field) not in (None, "", mint) for field in ("mint", "mint_address"))
            or not _complete_trace(status["logMessages"], program, action)
        ):
            return None
        opening = action == _INIT
        if (
            (opening and (typ != "transfer" or qty >= 0))
            or (not opening and (typ not in ("transfer", "income") or qty <= 0))
            or p["side"] != ("out" if opening else "in")
        ):
            return None
        # Der Mapper kontrolliert Konten, Summen, Eigentümer, Genauigkeit
        # und doppelte Token-Indizes des vollständigen RPC-Datensatzes.
        legs = [v for v in transaction_rows(owner, sig, tx, {mint: asset}) if v.get("mint")]
        movement, = legs
        if (movement["mint"] != mint or movement["side"] != p["side"]
                or Decimal(movement["quantity"]) != abs(qty)):
            return None
        pre, post = status["preTokenBalances"], status["postTokenBalances"]
        # Beim Einrichten muss das Auftragskonto neu sein und bei voller
        # Auflösung verschwinden. Kein Restbetrag und keine fremde Währung.
        empty, funded = (pre, post) if opening else (post, pre)
        if _units(empty, keys, reserve, mint, order) is not None:
            return None
        units, decimals = _units(funded, keys, reserve, mint, order)
        before = _units(pre, keys, token, mint, owner) or (0, decimals)
        after = _units(post, keys, token, mint, owner) or (0, decimals)
        if (
            before[1] != decimals or after[1] != decimals or units <= 0
            or after[0] - before[0] != (-units if opening else units)
            or Decimal(units).scaleb(-decimals) != abs(qty)
        ):
            return None
        expiration = None
        if shape.amount_at is not None:
            start = shape.amount_at
            if int.from_bytes(data[start:start + 8], "little") != units:
                return None
            if program == _V1:
                if data[24] != int(len(data) == 33):
                    return None
                if data[24]:
                    expiration = int.from_bytes(data[25:33], "little", signed=True)
        return _Leg(action, eid, typ, when, sig, program, order, reserve, owner, token, mint,
                    asset, decimals, units, abs(qty), expiration)
    except (AttributeError, ArithmeticError, IndexError, KeyError, TypeError, ValueError,
            RecursionError, SyntaxError, OSError):
        return None


def _failed_without_tokens(sig, asset, qty, payload) -> bool:
    """Ein protokollierter Fehlversuch ohne Tokenwirkung ist keine Füllung."""
    try:
        p = json.loads(payload)
        tx = receipt_transaction(p)
        status = tx["meta"]
        before = status["preTokenBalances"]
        return bool(
            isinstance(status["err"], dict) and status["err"]
            and isinstance(before, list) and before == status["postTokenBalances"]
            and sig and sig == p["tx_id"] == tx["transaction"]["signatures"][0]
            and (asset == "SOL" or qty == 0)
        )
    except (AttributeError, ArithmeticError, IndexError, KeyError, TypeError, ValueError,
            RecursionError, SyntaxError, OSError):
        return False


def verified_order_returns(con) -> list[OrderReturn]:
    data = con.execute("""
        select e.event_id, e.event_time, e.event_type, e.tx_id, coalesce(nullif(e.account,''), e.wallet),
               e.asset, e.quantity, r.payload_json, e.quote_asset, e.quote_quantity,
               e.fee_asset,e.fee_quantity
        from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and (contains(r.payload_json, ?) or contains(r.payload_json, ?))
    """, [_V1, _V2]).fetchall()
    groups: dict[str, list[_Leg]] = defaultdict(list)
    unique = Counter()
    for eid, when, typ, sig, wallet, asset, qty, payload, quote, quoted, fee, charge in data:
        if asset == "SOL":
            continue
        unique[sig] += 1
        if quote is not None or quoted is not None or not qty or "Order" not in payload:
            continue
        if charge and (fee != "SOL" or charge < 0):
            continue
        item = _leg(eid, when, typ, sig, wallet, asset, qty, payload)
        if item is not None:
            groups[item.order].append(item)
    result = []
    for order, pair in groups.items():
        if len(pair) != 2:
            continue
        outgoing, returned = sorted(pair, key=lambda x: x.timestamp)
        if (
            outgoing.action != _INIT or returned.action not in (_CANCEL, _EXPIRED)
            or outgoing.timestamp >= returned.timestamp
            or outgoing.signature == returned.signature
            or unique[outgoing.signature] != 1 or unique[returned.signature] != 1
            or outgoing.program != returned.program or outgoing.reserve != returned.reserve
            or outgoing.token_account != returned.token_account or outgoing.owner != returned.owner
            or (outgoing.mint, outgoing.asset, outgoing.decimals, outgoing.amount)
            != (returned.mint, returned.asset, returned.decimals, returned.amount)
        ):
            continue
        if returned.action == _EXPIRED and (
            outgoing.expiration is None or returned.timestamp.timestamp() < outgoing.expiration
        ):
            continue
        if any(
            row[3] not in {outgoing.signature, returned.signature}
            and (order in row[7] or outgoing.reserve in row[7])
            and not _failed_without_tokens(row[3], row[5], row[6], row[7])
            for row in data
        ):
            continue
        result.append(OrderReturn(
            outgoing.event_id, returned.event_id, outgoing.asset, outgoing.quantity, outgoing.owner,
        ))
    return sorted(result, key=lambda pair: pair.deposit_event_id)


def apply_order_returns(store) -> None:
    with store.connect() as con:
        pairs = verified_order_returns(con)
        if pairs:
            con.execute(
                """update canonical_events set event_type='transfer'
                   where source='solana_rpc' and event_type='income' and quantity>0
                   and event_id in (select unnest(?::varchar[]))""",
                [[i.withdrawal_event_id for i in pairs]],
            )


def affected_refund_batches(store, changed_batch: str) -> list[str]:
    """Bei einer neuen Auftragsquelle frühere Rückgaben aus ihren Rohzeilen prüfen."""
    with store.connect() as con:
        return [r[0] for r in con.execute("""
            select distinct r.batch_id from raw_objects r
            join canonical_events e using (raw_object_id)
            where e.source='solana_rpc' and e.quantity>0 and r.batch_id<>?
              and (
                (e.event_type='transfer' and e.asset <> 'SOL'
                 and (contains(r.payload_json, 'CancelOrder') or contains(r.payload_json, 'CancelExpiredOrder')))
                or (e.event_type='trade' and contains(r.payload_json, 'FlashFillOrder'))
              )
              and exists (
                select 1 from raw_objects changed where changed.batch_id=?
                and (contains(changed.payload_json, ?) or contains(changed.payload_json, ?))
              )
            order by r.batch_id
        """, [changed_batch, changed_batch, _V1, _V2]).fetchall()]


def order_positions(store, events) -> tuple[OrderReturn, ...]:
    """Reservierungen nur bei noch unverändertem, vollständigem Transferpaar."""
    eligible = {
        event.event_id: event for event in events
        if event.source == "solana_rpc" and event.event_type == "transfer" and event.asset != "SOL"
    }
    if not eligible:
        return ()
    with store.connect() as con:
        pairs = verified_order_returns(con)
    positions = []
    for pair in pairs:
        opening = eligible.get(pair.deposit_event_id)
        refund = eligible.get(pair.withdrawal_event_id)
        if (
            opening and refund and opening.quantity == -pair.quantity and refund.quantity == pair.quantity
            and opening.asset == refund.asset == pair.asset
            and (opening.account or opening.wallet) == pair.wallet == (refund.account or refund.wallet)
        ):
            positions.append(pair)
    return tuple(positions)


def reserve_name(wallet: str) -> str:
    return "Jupiter-Reserve " + sha256(wallet.encode()).hexdigest()[:16]


def reserve_accounts(store, events, settled=()) -> dict[str, str]:
    """Ein internes Auftragskonto pro Wallet für den Zeitraum zwischen Sperre und Rückgabe."""
    return {
        event_id: reserve_name(pair.wallet)
        for pair in (*order_positions(store, events), *settled)
        for event_id in (pair.deposit_event_id, pair.withdrawal_event_id) if event_id
    }


def pending_order_returns(con) -> list[ReviewIssue]:
    """Ein Software-Update verändert keine bestehenden Steuerläufe."""
    candidates = dict(con.execute("""
        select e.event_id,e.event_time from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and e.event_type='income' and e.quantity>0
          and (contains(r.payload_json,'CancelOrder') or contains(r.payload_json,'CancelExpiredOrder'))
          and not exists (select 1 from ai_correction_overrides o where o.kind='event' and o.target_id=e.event_id)
    """).fetchall())
    if not candidates:
        return []
    years = Counter(
        reporting_tax_year(candidates[p.withdrawal_event_id]) for p in verified_order_returns(con)
        if p.withdrawal_event_id in candidates
    )
    return [
        ReviewIssue(
            code="jupiter_order_return_rebuild_pending", severity="high", blocks_export=False,
            scope=f"jupiter:returns:year:{year}", tax_year=year,
            message=(
                f"{year} sind {count} vollständige Jupiter-Rückgaben im Altstand als neuer Eingang gebucht. "
                "Im Dashboard unter „Technische Prüfdetails“ die bestehenden Daten neu berechnen "
                "und anschließend die betroffenen FIFO-Lose und Folgejahre vergleichen."
            ),
        )
        for year, count in sorted(years.items())
    ]
