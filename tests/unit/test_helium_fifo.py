from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.helium_fifo import (
    HeliumFifoEvidenceError,
    HeliumFifoPosition,
    helium_fifo_input_state,
    load_helium_fifo_positions,
)


ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
IOT = 'iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns'
VSR = 'hvsrNC3NKbcryqDs2DocYHZ9yPKEVzdSjQG6RVtK1s8'


def _b58(value):
    number = int.from_bytes(value, 'big')
    result = ''
    while number:
        number, remainder = divmod(number, 58)
        result = ALPHABET[remainder] + result
    return '1' * (len(value) - len(value.lstrip(b'\0'))) + result


@pytest.fixture
def position_evidence(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / 'evidence.duckdb')
    monkeypatch.setenv('STEUERREPORT_PRIVATE_CONFIG_DIR', str(tmp_path))
    wallet, registrar, position, vault, own_account, authority, position_ata = (
        _b58(bytes([index]) * 32) for index in range(1, 8)
    )
    monkeypatch.setenv('STEUERREPORT_PRIMARY_SOLANA_WALLET', wallet)
    keys = [wallet, registrar, position, vault, own_account, authority, position_ata, IOT, VSR]
    dates = [datetime(2025, 6, 8, 10, tzinfo=timezone.utc), datetime(2025, 6, 15, 11, tzinfo=timezone.utc)]
    transactions = [_b58(bytes([index])*64) for index in (71, 72)]
    batch = store.create_import_batch(ImportBatchCreate(source='solana_rpc', filename='known.json', file_hash='original'))
    events = []
    originals = tmp_path / 'helium_fifo_originals'
    originals.mkdir()
    manifest = tmp_path / 'helium_fifo_positions.json'
    raw_quantity = 2_500_001
    quantity = Decimal('2.500001')

    def instruction(name, accounts, amount=None):
        discriminator = hashlib.sha256(f'global:{name}'.encode()).digest()[:8]
        arguments = amount.to_bytes(8, 'little') if amount is not None else b''
        return {'programId': VSR, 'accounts': accounts, 'data': _b58(discriminator + arguments)}

    def balance(account, owner, amount):
        return {'accountIndex': keys.index(account), 'mint': IOT, 'owner': owner,
                'uiTokenAmount': {'amount': str(amount), 'decimals': 6}}

    origin_rows = [
        {
            'instructions': [instruction('deposit_v0', [registrar, position, vault, IOT, own_account, wallet], raw_quantity)],
            'preTokenBalances': [balance(own_account, wallet, raw_quantity)],
            'postTokenBalances': [balance(own_account, wallet, 0), balance(vault, position, raw_quantity)],
        },
        {
            'instructions': [instruction('withdraw_v0', [wallet, registrar, position, authority, position_ata, vault, IOT, own_account], raw_quantity),
                             instruction('close_position_v0', [wallet, position, registrar, authority, position_ata, wallet])],
            'preTokenBalances': [balance(vault, position, raw_quantity), balance(own_account, wallet, 0)],
            'postTokenBalances': [balance(own_account, wallet, raw_quantity)],
        },
    ]
    record = {'asset': 'IOT'}
    paths = []
    for index, (action, time, signature, original) in enumerate(zip(('deposit', 'withdrawal'), dates, transactions, origin_rows, strict=True)):
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(row_number=index + 1, payload_json=json.dumps({
            'wallet_address': wallet, 'signature': signature, 'timestamp_utc': time.isoformat(),
            'event_type': 'swap_out_aggregated' if action == 'deposit' else 'transfer',
            'asset': 'IOT', 'quantity': str(-quantity if action == 'deposit' else quantity),
        })))
        [event] = store.add_canonical_events([CanonicalEventCreate(source='solana_rpc', event_time=time, event_type='transfer',
            asset='IOT', quantity=(-quantity if action == 'deposit' else quantity), account=wallet, tx_id=signature,
            raw_object_id=raw.raw_object_id, source_ref=signature)])
        events.append(event)
        result = {'slot': 2_000 + index, 'blockTime': int(time.timestamp()),
                  'transaction': {'signatures': [signature], 'message': {'accountKeys': [
                      {'pubkey': key, 'signer': key == wallet} for key in keys], 'instructions': original['instructions']}},
                  'meta': {'err': None, 'preTokenBalances': original['preTokenBalances'], 'postTokenBalances': original['postTokenBalances']}}
        value = json.dumps({'jsonrpc': '2.0', 'result': result}).encode()
        digest = hashlib.sha256(value).hexdigest()
        path = originals / f'{digest}.json'
        path.write_bytes(value)
        paths.append(path)
        record[f'{action}_event_id'] = event.event_id
        record[f'{action}_sha256'] = digest
    manifest.write_text(json.dumps({'version': 1, 'positions': [record]}), encoding='utf-8')
    return store, events, manifest, paths


def test_helium_proof_preserves_exact_quantity_and_detects_original_tampering(position_evidence):
    store, (deposit, withdrawal), _, (deposit_original, _) = position_evidence
    first_binding, complete = helium_fifo_input_state()
    assert complete and first_binding
    assert load_helium_fifo_positions(store, [withdrawal, deposit]) == (
        HeliumFifoPosition(deposit.event_id, withdrawal.event_id, 'IOT', Decimal('2.500001'), deposit.account),
    )

    original = deposit_original.read_bytes()
    deposit_original.write_bytes(original + b' ')
    assert helium_fifo_input_state() != (first_binding, True)
    assert not helium_fifo_input_state()[1]
    with pytest.raises(HeliumFifoEvidenceError, match='helium_fifo_evidence_invalid'):
        load_helium_fifo_positions(store, [deposit, withdrawal])


def test_helium_proof_rejects_mismatched_canonical_time_and_duplicate_positions(position_evidence):
    store, (deposit, withdrawal), manifest, _ = position_evidence
    altered = withdrawal.model_copy(update={'event_time': withdrawal.event_time + timedelta(seconds=1)})
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, [deposit, altered])

    data = json.loads(manifest.read_text(encoding='utf-8'))
    data['positions'].append(data['positions'][0])
    manifest.write_text(json.dumps(data), encoding='utf-8')
    assert not helium_fifo_input_state()[1]
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, [deposit, withdrawal])


def test_helium_proof_removal_is_distinct_from_invalid_config(position_evidence):
    store, events, manifest, _ = position_evidence
    binding, complete = helium_fifo_input_state()
    assert complete and load_helium_fifo_positions(store, events, expected_binding=binding)
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, events, expected_binding=None)
    manifest.unlink()
    assert helium_fifo_input_state() == (None, True)
    assert load_helium_fifo_positions(store, events, expected_binding=None) == ()
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, events, expected_binding=binding)


def test_helium_proof_requires_the_actual_mint_for_the_canonical_symbol(position_evidence):
    store, events, manifest, _ = position_evidence
    data = json.loads(manifest.read_text(encoding='utf-8'))
    data['positions'][0]['asset'] = 'MOBILE'
    manifest.write_text(json.dumps(data), encoding='utf-8')
    assert helium_fifo_input_state()[1]
    renamed = [event.model_copy(update={'asset': 'MOBILE'}) for event in events]
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, renamed)


def test_helium_proof_refuses_an_original_supplied_via_symlink(position_evidence):
    store, events, _, (deposit_original, _) = position_evidence
    archived = deposit_original.with_suffix('.archive')
    deposit_original.rename(archived)
    try:
        deposit_original.symlink_to(archived)
    except (NotImplementedError, OSError):
        pytest.skip('local environment does not support symlinks')
    assert not helium_fifo_input_state()[1]
    with pytest.raises(HeliumFifoEvidenceError):
        load_helium_fifo_positions(store, events)


@pytest.mark.parametrize("with_proven_mirror", [True, False])
def test_full_rebuild_keeps_sealed_principal_and_only_a_proven_swap_mirror(
    position_evidence, with_proven_mirror,
):
    store, (deposit, withdrawal), manifest, originals = position_evidence
    before_binding = helium_fifo_input_state()
    before_evidence = [path.read_bytes() for path in (manifest, *originals)]
    [batch] = store.list_import_batches()
    receipt_raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        row_number=3, payload_json=json.dumps({
            "wallet_address": deposit.account, "signature": deposit.tx_id,
            "timestamp_utc": deposit.event_time.isoformat(), "event_type": "swap_in_aggregated",
            "asset": "SYNTHETIC_POSITION_RECEIPT", "quantity": "1", "fee_asset": "SOL", "fee_quantity": "0",
        }),
    ))
    receipt = store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", event_type="unknown", event_time=deposit.event_time,
        asset="SYNTHETIC_POSITION_RECEIPT", quantity=Decimal(0),
        account=deposit.account, tx_id=deposit.tx_id, source_ref=deposit.tx_id,
        raw_object_id=receipt_raw.raw_object_id, fee_asset="SOL",
    ))
    other_raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        row_number=4, payload_json=json.dumps({
            "wallet_address": deposit.account, "signature": deposit.tx_id,
            "timestamp_utc": deposit.event_time.isoformat(), "event_type": "transfer",
            "asset": "SOL", "quantity": "-0.001", "history_mapper_version": "2",
        }),
    ))
    other = store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", event_type="transfer", event_time=deposit.event_time, asset="SOL",
        quantity=Decimal("-0.001"), account=deposit.account,
        tx_id=deposit.tx_id, source_ref=deposit.tx_id, raw_object_id=other_raw.raw_object_id,
        confidence=Decimal("0.90"),
    ))
    if not with_proven_mirror:
        with store.connect() as con:
            con.execute("delete from canonical_events where event_id=?", [receipt.event_id])
    before = store.list_canonical_events()
    client = TestClient(create_app(store))
    if with_proven_mirror:
        for _ in range(2):
            assert client.post("/api/v1/pipeline/rebuild").status_code == 200
            actual = {event.event_id: event for event in store.list_canonical_events()}
            assert set(actual) == {event.event_id for event in (deposit, withdrawal, receipt, other)}
            assert actual[deposit.event_id].event_type == actual[withdrawal.event_id].event_type == "transfer"
            assert -actual[deposit.event_id].quantity == actual[withdrawal.event_id].quantity == Decimal("2.500001")
            assert actual[receipt.event_id].event_type == "unknown" and actual[receipt.event_id].quantity == 0
            assert actual[receipt.event_id].fee_asset == "SOL" and actual[receipt.event_id].fee_quantity is None
            assert load_helium_fifo_positions(store, actual.values(), expected_binding=before_binding[0])
    else:
        with pytest.raises(HeliumFifoEvidenceError, match="helium_fifo_evidence_invalid"):
            client.post("/api/v1/pipeline/rebuild")
        assert store.list_canonical_events() == before
    assert helium_fifo_input_state() == before_binding
    assert [path.read_bytes() for path in (manifest, *originals)] == before_evidence
