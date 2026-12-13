"""Bind Helium VSR principal returns to their exact canonical transfers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from types import EllipsisType
from typing import Any

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.private_settings import private_config_path, private_state_root, private_value


_MANIFEST_NAME = "helium_fifo_positions.json"
_ORIGINALS_DIR = "helium_fifo_originals"
HELIUM_FIFO_CONFIG_INPUTS = (_MANIFEST_NAME, _ORIGINALS_DIR)
_MAX_MANIFEST = 128 * 1024
_MAX_ORIGINAL = 8_000_000
_SHA256 = re.compile(r"[0-9a-f]{64}")
_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_PATTERN = re.compile(f"[{_BASE58}]+")
_VSR_PROGRAM = "hvsrNC3NKbcryqDs2DocYHZ9yPKEVzdSjQG6RVtK1s8"
_HELIUM_MINTS = {
    "IOT": "iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns",
    "MOBILE": "mb1eu7TzEc71KxDpsmsKoucSSuuoGLv1drys1oP2jh6",
}
HELIUM_FIFO_RUN_BINDING_KEY = "tax.helium_fifo_input_binding.v1"


@dataclass(frozen=True)
class HeliumFifoPosition:
    deposit_event_id: str
    withdrawal_event_id: str
    asset: str
    quantity: Decimal
    wallet: str | None = None


@dataclass(frozen=True)
class _PositionRef:
    deposit_event_id: str
    withdrawal_event_id: str
    asset: str
    deposit_sha256: str
    withdrawal_sha256: str


@dataclass(frozen=True)
class _Originals:
    binding: str | None
    complete: bool
    positions: tuple[_PositionRef, ...] = ()
    by_digest: dict[str, bytes] | None = None


@dataclass(frozen=True)
class _Transaction:
    slot: int
    epoch: int
    keys: tuple[str, ...]
    instructions: tuple[dict[str, Any], ...]
    meta: dict[str, Any]


class HeliumFifoEvidenceError(ValueError):
    """The configured evidence is incomplete or disagrees with the ledger."""


def _require(condition: object) -> None:
    if not condition:
        raise HeliumFifoEvidenceError("helium_fifo_evidence_invalid")


def _manifest_path() -> Path:
    directory = Path(os.environ.get("STEUERREPORT_PRIVATE_CONFIG_DIR", private_state_root() / "configs")).expanduser()
    candidate = directory / _MANIFEST_NAME
    try:
        candidate.lstat()
    except FileNotFoundError:
        return private_config_path(_MANIFEST_NAME)
    except OSError:
        pass
    return candidate


def _read_regular(path: Path, size_limit: int) -> bytes:
    expected = path.lstat()
    _require(stat.S_ISREG(expected.st_mode))
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        _require(stat.S_ISREG(opened.st_mode) and os.path.samestat(expected, opened))
        content = handle.read(size_limit + 1)
    _require(len(content) <= size_limit)
    return content


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _json(content: bytes) -> dict[str, Any]:
    result = json.loads(content, object_pairs_hook=_json_object)
    _require(isinstance(result, dict))
    return result


def _rpc_result(content: bytes) -> dict[str, Any]:
    response = _json(content)
    _require(response.get("error") is None)
    tx = response.get("result", response)
    _require(isinstance(tx, dict))
    meta = tx.get("meta")
    _require(isinstance(meta, dict) and "err" in meta and meta["err"] is None)
    _require(all(isinstance(meta.get(field), list) for field in ("preTokenBalances", "postTokenBalances")))
    transaction = tx.get("transaction")
    _require(isinstance(transaction, dict) and isinstance(transaction.get("signatures"), list) and transaction["signatures"])
    message = transaction.get("message")
    _require(isinstance(message, dict) and isinstance(message.get("accountKeys"), list) and isinstance(message.get("instructions"), list))
    _require(type(tx.get("slot")) is int and tx["slot"] > 0 and type(tx.get("blockTime")) is int)
    return tx


def _parse_manifest(content: bytes) -> tuple[_PositionRef, ...]:
    result = _json(content)
    _require(set(result) == {"version", "positions"} and type(result["version"]) is int and result["version"] == 1)
    _require(isinstance(result["positions"], list))
    positions: list[_PositionRef] = []
    seen_events: set[str] = set()
    seen_digests: set[str] = set()
    for row in result["positions"]:
        _require(isinstance(row, dict) and set(row) == set(_PositionRef.__dataclass_fields__))
        _require(all(isinstance(value, str) and value for value in row.values()))
        position = _PositionRef(**row)
        _require(position.asset in _HELIUM_MINTS)
        for event_id in (position.deposit_event_id, position.withdrawal_event_id):
            _require(event_id not in seen_events)
            seen_events.add(event_id)
        for digest in (position.deposit_sha256, position.withdrawal_sha256):
            _require(_SHA256.fullmatch(digest) and digest not in seen_digests)
            seen_digests.add(digest)
        positions.append(position)
    return tuple(positions)


def _read_inputs() -> _Originals:
    path = _manifest_path()
    fingerprint = hashlib.sha256(b"helium_fifo_positions/v1\0")
    try:
        content = _read_regular(path, _MAX_MANIFEST)
    except FileNotFoundError:
        return _Originals(None, True)
    except (OSError, HeliumFifoEvidenceError) as failure:
        fingerprint.update(b"unreadable-manifest" if isinstance(failure, OSError) else b"unsafe-manifest")
        return _Originals(fingerprint.hexdigest(), False)
    fingerprint.update(hashlib.sha256(content).digest())
    try:
        positions = _parse_manifest(content)
    except (ValueError, RecursionError):
        return _Originals(fingerprint.hexdigest(), False)

    directory = path.parent / _ORIGINALS_DIR
    supplied: dict[str, bytes] = {}
    complete = True
    digests = {digest for ref in positions for digest in (ref.deposit_sha256, ref.withdrawal_sha256)}
    for digest in sorted(digests):
        fingerprint.update(bytes.fromhex(digest))
        try:
            _require(stat.S_ISDIR(directory.lstat().st_mode))
            content = _read_regular(directory / f"{digest}.json", _MAX_ORIGINAL)
        except FileNotFoundError:
            fingerprint.update(b"missing-original\0")
            complete = False
            continue
        except (OSError, HeliumFifoEvidenceError) as failure:
            fingerprint.update(b"unreadable-original\0" if isinstance(failure, OSError) else b"unsafe-original\0")
            complete = False
            continue
        actual = hashlib.sha256(content)
        fingerprint.update(actual.digest())
        if actual.hexdigest() != digest:
            complete = False
            continue
        supplied[digest] = content
        try:
            _rpc_result(content)
        except (ValueError, RecursionError):
            complete = False
    return _Originals(fingerprint.hexdigest(), complete, positions, supplied)


def helium_fifo_input_state() -> tuple[str | None, bool]:
    """Return the binding and completeness of the exact official proof files."""
    state = _read_inputs()
    return state.binding, state.complete


def helium_fifo_input_binding() -> str | None:
    return helium_fifo_input_state()[0]


def _base58(value: object, max_length: int) -> bytes:
    _require(isinstance(value, str) and len(value) <= max_length and _BASE58_PATTERN.fullmatch(value))
    integer = 0
    for char in value:
        integer = integer * len(_BASE58) + _BASE58.index(char)
    zeros = len(value) - len(value.lstrip("1"))
    return bytes(zeros) + integer.to_bytes((integer.bit_length() + 7) // 8, "big")


def _event_signature(event: CanonicalEvent, raw: dict[str, Any]) -> str:
    candidates = set()
    for value in (event.tx_id, raw.get("signature"), raw.get("source_tx_id"), raw.get("tx_id")):
        if isinstance(value, str) and 64 <= len(value) <= 90 and _BASE58_PATTERN.fullmatch(value) and len(_base58(value, 90)) == 64:
            candidates.add(value)
    _require(len(candidates) == 1)
    return next(iter(candidates))


def _epoch(stamp: datetime) -> float:
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def _transaction(content: bytes, event: CanonicalEvent, raw: dict[str, Any], wallet: str) -> _Transaction:
    tx = _rpc_result(content)
    meta = tx["meta"]
    message = tx["transaction"]["message"]
    signatures = tx["transaction"]["signatures"]
    _require(signatures[0] == _event_signature(event, raw))
    slot, epoch = tx["slot"], tx["blockTime"]
    _require(epoch == _epoch(event.event_time))

    accounts = message["accountKeys"]
    _require(isinstance(accounts, list) and accounts)
    keys = tuple(row["pubkey"] for row in accounts)
    _require(all(isinstance(key, str) and len(_base58(key, 44)) == 32 for key in keys) and len(set(keys)) == len(keys))
    signers = frozenset(row["pubkey"] for row in accounts if row.get("signer") is True)
    _require(wallet in signers)
    top = message["instructions"]
    inner = meta.get("innerInstructions") or []
    _require(isinstance(top, list) and isinstance(inner, list))
    instructions = tuple(top + [instruction for step in inner for instruction in step["instructions"]])
    return _Transaction(slot, epoch, keys, instructions, meta)


def _vsr_instruction(tx: _Transaction, name: str, min_accounts: int, *, carries_quantity: bool = True) -> tuple[list[str], int]:
    discriminator = hashlib.sha256(f"global:{name}".encode()).digest()[:8]
    matches = []
    for row in tx.instructions:
        if row.get("programId") != _VSR_PROGRAM:
            continue
        data = _base58(row.get("data"), 256)
        if data[:8] != discriminator:
            continue
        accounts = row["accounts"]
        _require(isinstance(accounts, list) and len(accounts) >= min_accounts and set(accounts) <= set(tx.keys))
        _require(len(data) == (16 if carries_quantity else 8))
        amount = int.from_bytes(data[8:], "little")
        _require(not carries_quantity or amount > 0)
        matches.append((accounts, amount))
    _require(len(matches) == 1)
    return matches[0]


def _token_delta(tx: _Transaction, token_account: str) -> dict[tuple[str, int, str], int]:
    target_index = tx.keys.index(token_account)
    delta: dict[tuple[str, int, str], int] = {}
    for direction, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        rows = [row for row in tx.meta[field] if row["accountIndex"] == target_index]
        _require(len(rows) <= 1)
        for token in rows:
            amount = token["uiTokenAmount"]
            decimals, encoded = amount["decimals"], amount["amount"]
            _require(type(decimals) is int and 0 <= decimals <= 18)
            _require(isinstance(encoded, str) and re.fullmatch(r"[0-9]{1,20}", encoded) and int(encoded) < 2**64)
            key = token["mint"], decimals, token["owner"]
            delta[key] = delta.get(key, 0) + direction * int(encoded)
    return delta


def _verified_route(deposit: _Transaction, withdrawal: _Transaction, wallet: str, mint: str, quantity: Decimal) -> tuple[str, str]:
    incoming, in_amount = _vsr_instruction(deposit, "deposit_v0", 6)
    outgoing, out_amount = _vsr_instruction(withdrawal, "withdraw_v0", 8)
    close, _ = _vsr_instruction(withdrawal, "close_position_v0", 6, carries_quantity=False)
    registrar, position, vault = outgoing[1], outgoing[2], outgoing[5]
    _require((incoming[0], incoming[1], incoming[2], incoming[3], incoming[5]) == (registrar, position, vault, mint, wallet))
    _require(outgoing[0] == close[5] == wallet and outgoing[6] == mint and in_amount == out_amount)
    _require(close[1:5] == [position, registrar, outgoing[3], outgoing[4]])
    _require(vault not in {outgoing[7], incoming[4]})
    source_delta = _token_delta(deposit, incoming[4])
    _require(len(source_delta) == 1)
    ((observed_mint, decimals, owner), delta), = source_delta.items()
    _require(observed_mint == mint and owner == wallet and delta == -in_amount)
    _require(_token_delta(deposit, vault) == {(mint, decimals, position): in_amount})
    _require(_token_delta(withdrawal, vault) == {(mint, decimals, position): -out_amount})
    _require(_token_delta(withdrawal, outgoing[7]) == {(mint, decimals, wallet): out_amount})
    _require(Decimal(out_amount).scaleb(-decimals) == quantity)
    return position, vault


def load_helium_fifo_positions(
    store: DuckDbStore, events: Iterable[CanonicalEvent], *, expected_binding: str | None | EllipsisType = ...
) -> tuple[HeliumFifoPosition, ...]:
    """Load complete, source-bound deposit and closed-withdrawal pairs."""
    state = _read_inputs()
    _require(state.complete and (expected_binding is Ellipsis or expected_binding == state.binding))
    return _validated_positions(store, events, state)


def helium_fifo_replay_anchors(store: DuckDbStore, batch_id: str) -> dict[str, CanonicalEvent]:
    state = _read_inputs()
    _require(state.complete)
    if not state.positions:
        return {}
    wanted = [identity for row in state.positions for identity in (row.deposit_event_id, row.withdrawal_event_id)]
    local = store.list_canonical_events(batch_id, event_ids=wanted)
    if not local:
        return {}
    _validated_positions(store, store.list_canonical_events(event_ids=wanted), state)
    anchors = {event.raw_object_id: event for event in local if event.raw_object_id is not None}
    _require(len(anchors) == len(local))
    return anchors


def _validated_positions(
    store: DuckDbStore, events: Iterable[CanonicalEvent], state: _Originals,
) -> tuple[HeliumFifoPosition, ...]:
    if not state.positions:
        return ()
    try:
        return _verify_positions(store, events, state)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError, OverflowError):
        raise HeliumFifoEvidenceError("helium_fifo_evidence_invalid") from None


def _replay_identity(event: CanonicalEventCreate) -> tuple:
    return (event.raw_object_id, event.source, event.source_ref, _epoch(event.event_time), event.tx_id,
            event.wallet, event.account, event.fee_asset, event.fee_quantity or Decimal(0))


def solana_helium_replay_plan(
    previous: list[CanonicalEvent],
    anchors: dict[str, CanonicalEvent],
    raw_events: dict[str | None, CanonicalEventCreate],
    normalized: list[CanonicalEventCreate],
) -> dict[int, CanonicalEvent]:
    """Keep strictly verified principal and its already neutralized swap mirror."""
    previous_by_identity: dict[tuple, list[CanonicalEvent]] = {}
    for event in previous:
        previous_by_identity.setdefault(_replay_identity(event), []).append(event)
    same_raw: dict[str | None, list[tuple[int, CanonicalEventCreate]]] = {}
    for index, event in enumerate(normalized):
        same_raw.setdefault(event.raw_object_id, []).append((index, event))
    retained: dict[int, CanonicalEvent] = {}
    for raw_id, anchor in anchors.items():
        original = raw_events.get(raw_id)
        if original is None:
            raise HeliumFifoEvidenceError("helium_fifo_evidence_invalid")
        _require(original.asset == anchor.asset and original.quantity == anchor.quantity)
        _require(_replay_identity(original)[:7] == _replay_identity(anchor)[:7])
        selected = [(index, row) for index, row in same_raw.get(raw_id, [])
                    if row.asset == anchor.asset and _replay_identity(row) == _replay_identity(anchor)]
        _require(len(selected) == 1)
        (index, row), = selected
        _require(index not in retained)
        retained[index] = anchor
        if row.event_type == "transfer" and row.quantity == anchor.quantity:
            _require((row.quote_asset, row.quote_quantity) == (anchor.quote_asset, anchor.quote_quantity))
            continue
        # An inferred swap in the same wallet can mirror the proved outgoing
        # deposit. It may keep its archived evidence-only row only if both
        # its raw-backed identity and exact principal agree.
        _require(anchor.quantity < 0 and row.event_type == "unknown" and row.quantity == 0)
        mirrors = [(mirror_index, candidate) for mirror_index, candidate in enumerate(normalized)
                   if candidate.raw_object_id != raw_id and candidate.source == anchor.source
                   and candidate.tx_id == anchor.tx_id and candidate.account == anchor.account
                   and candidate.event_type == "trade" and candidate.asset == anchor.asset
                   and candidate.quantity == anchor.quantity and candidate.quote_asset is None
                   and candidate.quote_quantity is None]
        _require(len(mirrors) == 1)
        (mirror_index, mirror), = mirrors
        before = previous_by_identity.get(_replay_identity(mirror), [])
        _require(len(before) == 1 and mirror_index not in retained)
        mirror_original, = before
        _require(mirror_original.event_type == "unknown" and mirror_original.quantity == 0
                 and mirror_original.quote_asset is None and mirror_original.quote_quantity is None)
        retained[mirror_index] = mirror_original
    return retained


def _verify_positions(store: DuckDbStore, events: Iterable[CanonicalEvent], state: _Originals) -> tuple[HeliumFifoPosition, ...]:
    configured = {private_value(key) for key in ("primary_solana_wallet", "secondary_solana_wallet")} - {""}
    wanted = {event_id for row in state.positions for event_id in (row.deposit_event_id, row.withdrawal_event_id)}
    by_event: dict[str, CanonicalEvent] = {}
    for event in events:
        if event.event_id in wanted:
            _require(event.event_id not in by_event)
            by_event[event.event_id] = event
    _require(set(by_event) == wanted)
    assert state.by_digest is not None
    verified = []
    used_positions: set[str] = set()
    used_vaults: set[str] = set()
    with store.connect() as db:
        for row in state.positions:
            deposit, withdrawal = by_event[row.deposit_event_id], by_event[row.withdrawal_event_id]
            wallet_by_event = []
            raw_by_event = []
            for event in (deposit, withdrawal):
                _require(event.source == "solana_rpc" and event.event_type == "transfer" and event.asset.upper() == row.asset)
                payload, = db.execute("select payload_json from raw_objects where raw_object_id=?", [event.raw_object_id]).fetchone()
                raw = _json(payload.encode())
                wallet = raw.get("wallet_address")
                _require(wallet in configured and wallet in {event.wallet, event.account})
                wallet_by_event.append(wallet)
                raw_by_event.append(raw)
            wallet = wallet_by_event[0]
            _require(wallet_by_event[1] == wallet and withdrawal.quantity > 0 and deposit.quantity == -withdrawal.quantity)
            original_deposit = _transaction(state.by_digest[row.deposit_sha256], deposit, raw_by_event[0], wallet)
            original_withdrawal = _transaction(state.by_digest[row.withdrawal_sha256], withdrawal, raw_by_event[1], wallet)
            _require(original_deposit.epoch < original_withdrawal.epoch and original_deposit.slot < original_withdrawal.slot)
            position, vault = _verified_route(original_deposit, original_withdrawal, wallet, _HELIUM_MINTS[row.asset], withdrawal.quantity)
            _require(position not in used_positions and vault not in used_vaults)
            used_positions.add(position)
            used_vaults.add(vault)
            verified.append(HeliumFifoPosition(row.deposit_event_id, row.withdrawal_event_id, row.asset, withdrawal.quantity, wallet))
    return tuple(verified)
