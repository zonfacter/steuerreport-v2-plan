"""Vorschlag für eine Journal-Spiegelung, kein Beweis der Inhaberschaft."""

from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import re

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.tax_wallet_fifo import WalletFifoOriginRawEvidence


def _text(payload: dict, key: str) -> str:
    return str(payload.get(key) or "").strip()


def _quantity(value: str) -> Decimal | None:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


_SUCCESS = {"completed", "successful", "success", "confirmed"}


def _same_journal_entry(
    source: CanonicalEvent,
    target: CanonicalEvent,
    evidence: dict[str, WalletFifoOriginRawEvidence],
    *,
    manual: bool,
    legacy: bool,
) -> bool:
    # Zwei Belege dokumentieren denselben Geldeingang aus verschiedenen
    # Perspektiven. Ein gemeinsames Symbol und eine nahe Uhrzeit reichen nicht.
    original = evidence.get(source.raw_object_id or "")
    ledger = evidence.get(target.raw_object_id or "")
    if (
        original is None
        or original.source != "binance"
        or not source.tx_id
        or (target.tx_id and source.tx_id != target.tx_id)
    ):
        return False
    first = original.payload
    if ledger is None:
        # Das alte HNT-Format führte den Spot-Eingang nur als Buchung.
        # Sender, Tracker und Einzahlung müssen diesen Ursprung stützen.
        return bool(
            legacy
            and not target.raw_object_id
            and not target.source_ref
            and not source.quote_asset
            and source.asset.upper() == "HNT"
            and _text(first, "TXID") == source.tx_id
            and _text(first, "Address")
            and _text(first, "Network").upper() == "HNT"
            and ("Status" not in first or _text(first, "Status").lower() in _SUCCESS)
            and ("Coin" not in first or _text(first, "Coin").upper() == "HNT")
            and ("Amount" not in first or _quantity(_text(first, "Amount")) == source.quantity)
        )
    second = ledger.payload
    same_batch = original.batch_id == ledger.batch_id
    combined = same_batch and manual and _text(second, "Operation").lower() == "deposit"
    user = _text(second, "User_ID") or _text(second, "User ID")
    owner = _text(first, "User_ID") or _text(first, "User ID")
    if (
        ledger.source != "binance"
        or ledger.raw_object_id == original.raw_object_id
        or (same_batch and not combined)
        or (not user and not combined)
        or (owner and owner != user)
        or _text(second, "Account").lower() != "spot"
        or _text(second, "Coin").upper() != target.asset.upper()
        or _quantity(_text(second, "Change")) != target.quantity
        or _text(first, "Status").lower() not in _SUCCESS
    ):
        return False
    operation = _text(second, "Operation").lower()
    if operation == "deposit":
        return bool(
            not source.quote_asset
            and _text(first, "TXID") == source.tx_id
            and _text(first, "Network")
            and _text(first, "Address")
            and _text(first, "Coin").upper() == source.asset.upper()
            and _quantity(_text(first, "Amount")) == source.quantity
        )
    received = _text(first, "Receive Amount").split()
    return bool(
        "buy" in operation
        and (source.quote_asset or "").upper() in {"EUR", "USD"}
        and source.quote_quantity
        and _text(first, "Transaction ID") == source.tx_id
        and source.tx_id in re.findall(r"[a-zA-Z0-9_-]+", _text(second, "Remark"))
        and len(received) == 2
        and received[1].upper() == source.asset.upper()
        and _quantity(received[0]) == source.quantity
    )


def journal_candidates(
    events: list[CanonicalEvent],
    evidence: dict[str, WalletFifoOriginRawEvidence],
    *,
    manual_deposits: frozenset[str] = frozenset(),
    legacy_hnt: frozenset[str] = frozenset(),
) -> dict[str, CanonicalEvent]:
    """Nur eindeutige mögliche Spiegelungen innerhalb der Binance-Vorschau.

    Verifizierte Transaktionspaare werden vor diesem Schritt verarbeitet.
    Zwei positive Onchain-Buchungen oder Gebühren liefern keinen Abgang.
    """
    sources: dict[tuple[str, Decimal], list[CanonicalEvent]] = defaultdict(list)
    targets: list[CanonicalEvent] = []
    users: set[str] = set()
    for event in events:
        if event.source != "binance" or event.quantity <= 0 or event.wallet:
            continue
        account = (event.account or "").lower()
        if event.event_type == "transfer" and account == "spot" and not event.quote_asset:
            targets.append(event)
            receipt = evidence.get(event.raw_object_id or "")
            if receipt:
                user = _text(receipt.payload, "User_ID") or _text(receipt.payload, "User ID")
                if user:
                    users.add(user)
        elif (
            (event.event_type == "transfer" and account == "binance")
            or (event.event_type == "trade" and account == "funding")
        ):
            sources[(event.asset.upper(), event.quantity)].append(event)

    # Ohne eindeutige Kontengrenze darf die Altdatei nicht auf mehrere
    # Inhaber verteilt werden. Ein möglicher Treffer bleibt ein Vorschlag.
    if len(users) > 1:
        return {}
    candidates: list[tuple[str, CanonicalEvent]] = []
    for target in targets:
        for origin in sources[(target.asset.upper(), target.quantity)]:
            elapsed = target.event_time - origin.event_time
            if elapsed < timedelta(0):
                continue
            if origin.event_type == "trade":
                # Bisheriger Funding/Spot-Vorschlag für einen Fiatkauf. Keine
                # Fortführung über verschiedene Transaktionskennungen hinweg.
                if (
                    elapsed > timedelta(days=1)
                    or (origin.quote_asset or "").upper() not in {"EUR", "USD"}
                    or not origin.quote_quantity
                    or target.tx_id != origin.tx_id
                    or origin.source_ref != target.source_ref
                    or (
                        (origin.raw_object_id or target.raw_object_id)
                        and not (origin.tx_id or origin.source_ref)
                    )
                ):
                    continue
            elif elapsed > timedelta(minutes=1) or not _same_journal_entry(
                origin, target, evidence,
                manual=origin.event_id in manual_deposits and not users,
                legacy=origin.event_id in legacy_hnt and not users,
            ):
                continue
            candidates.append((target.event_id, origin))
    incoming = Counter(key for key, _ in candidates)
    outgoing = Counter(source.event_id for _, source in candidates)
    return {
        key: source
        for key, source in candidates
        if incoming[key] == 1 and outgoing[source.event_id] == 1
    }
