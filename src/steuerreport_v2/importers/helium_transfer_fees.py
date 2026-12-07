"""Reconcile one HNT payer fee across accepted Helium Legacy records."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from threading import RLock

from steuerreport_v2.contracts.events import CanonicalEventCreate


CONFLICT_PREFIX = "normalization.helium_transfer_fee.v1:"
NORMALIZATION_LOCK = RLock()
HASH_PATTERN = r"[A-Za-z0-9_./+\-]{43}=?"
FeeScope = tuple[str, str]


def fee_scope(account: str | None, tx_id: str | None) -> FeeScope | None:
    if not account or not tx_id:
        return None
    if re.fullmatch(HASH_PATTERN, tx_id):
        tx_id = tx_id.translate(str.maketrans("./+", "-_-")).removesuffix("=")
    return account, tx_id


def fee_candidate(event: CanonicalEventCreate) -> bool:
    return event.fee_asset == "HNT" or (
        event.asset == "HNT" and event.event_type in {"fee", "transfer"} and event.quantity < 0
    )


def batch_scopes(con, batch_id: str) -> set[FeeScope]:
    rows = con.execute(
        """select distinct e.account, e.tx_id from canonical_events e
           join raw_objects r using (raw_object_id) where r.batch_id=? and e.source='helium'
             and (e.fee_asset='HNT' or (e.asset='HNT' and e.event_type in ('fee','transfer')))""",
        [batch_id],
    ).fetchall()
    return {key for account, tx in rows if (key := fee_scope(account, tx)) is not None}


@dataclass(frozen=True)
class FeeEvidence:
    event_id: str
    claimed_fee: Decimal | None
    attached_fee: Decimal | None
    explicit_fee: Decimal | None
    approved_fee: bool
    protected: bool

    @property
    def automatic(self) -> bool:
        return self.claimed_fee is not None and not self.protected and self.explicit_fee is None


def _fee_posting(kind, asset, quantity, fee_asset, fee_amount):
    if fee_asset == "HNT" and fee_amount:
        return abs(fee_amount)
    if kind == "fee" and asset == "HNT" and quantity < 0:
        return -quantity
    return None


def _approved_fee(original, corrected):
    if any(original[field] != corrected[field] for field in ("fee_asset", "fee_quantity")):
        return True
    fee_event = (
        (original["event_type"], original["asset"]) == ("fee", "HNT")
        or (corrected["event_type"], corrected["asset"]) == ("fee", "HNT")
    )
    return fee_event and any(
        original[field] != corrected[field] for field in ("event_type", "asset", "quantity")
    )


def _evidence(row, normalizer, fee_decisions):
    event_id, account, tx, kind, asset, quantity, fee_asset, fee_amount, raw_id, payload, old, new = row
    posted_fee = _fee_posting(kind, asset, quantity, fee_asset, fee_amount)
    native_fee = None
    if payload is not None:
        raw = json.loads(payload)
        base = normalizer._row_to_event("helium", raw_id, raw)
        if (base is not None and base.quantity == quantity and base.event_type == kind and base.asset == asset
                and fee_scope(base.account, base.tx_id) == (account, tx)):
            native_fee = normalizer.legacy_hnt_transfer_fee(raw, base)
    approved_fee = event_id in fee_decisions
    if approved_fee or (old is not None and old != new):
        # Preserve the approved row, including its unchanged fee fields. A
        # deliberate removal is authoritative for the payer's whole debit.
        return FeeEvidence(event_id, native_fee, fee_amount, posted_fee,
                           approved_fee or posted_fee is not None or _approved_fee(json.loads(old), json.loads(new)), True)
    if posted_fee is not None and (native_fee is None or posted_fee != native_fee):
        return FeeEvidence(event_id, native_fee, fee_amount, posted_fee, False, False)
    return FeeEvidence(event_id, native_fee, fee_amount, None, False, fee_asset not in {None, "HNT"})


def _choose(events):
    claims = {e.claimed_fee for e in events if e.claimed_fee is not None}
    approvals = [e.explicit_fee for e in events if e.approved_fee]
    explicit = [e.explicit_fee for e in events if e.explicit_fee is not None and not e.approved_fee]
    if approvals:
        conflict = len(set(approvals)) > 1 or len([fee for fee in (*approvals, *explicit) if fee is not None]) > 1
        conflict = conflict or (bool(explicit) and approvals[0] != explicit[0])
        return None, "authoritative" if conflict else None
    if explicit:
        conflict = len(explicit) > 1 or bool(claims - {explicit[0]})
        return None, "explicit" if conflict else None
    if len(claims) > 1:
        return None, "native"
    if not claims:
        return None, None
    selected = next((e.event_id for e in events if e.automatic), None)
    return selected, "protected" if selected is None else None


def _scope_key(scope: FeeScope) -> str:
    digest = hashlib.sha256(json.dumps(scope, ensure_ascii=True).encode()).hexdigest()
    return CONFLICT_PREFIX + digest


def confirmed_fee_decision_ids(con, override_ids):
    if not override_ids:
        return set()
    # A confirmed set/remove sequence can return to the exact original row.
    # The approved selected patches still record the deliberate removal.
    return {event_id for (event_id,) in con.execute(
        """select distinct json_extract_string(change.value, '$.target_id')
           from ai_change_sets s, lateral json_each(s.data_json, '$.draft.changes') as change
           where s.status='applied'
             and json_extract_string(change.value, '$.kind')='event'
             and json_extract_string(change.value, '$.target_id') in (select unnest(?::VARCHAR[]))
             and list_contains(cast(json_extract(s.data_json,'$.preview.selected_indices') as INTEGER[]),
                               cast(change.key as INTEGER))
             and (json_exists(change.value, '$.patch.fee_asset') or json_exists(change.value, '$.patch.fee_quantity'))""",
        [list(override_ids)],
    ).fetchall()}


def reconcile(con, scopes: set[FeeScope], normalizer, *, selected_fee_changes=frozenset()) -> dict[str, Decimal | None]:
    if not scopes:
        return {}
    accounts, tx_ids = zip(*sorted(scopes), strict=True)
    rows = con.execute(
        """
        with scopes as (select unnest(?::VARCHAR[]) as account, unnest(?::VARCHAR[]) as tx)
        select e.event_id, s.account, s.tx, e.event_type, e.asset, e.quantity,
               e.fee_asset, e.fee_quantity, r.raw_object_id, r.payload_json,
               o.original_json, o.corrected_json
        from canonical_events e
        join scopes s on s.account=e.account and s.tx=case
            when regexp_full_match(e.tx_id, ?) then rtrim(translate(e.tx_id, './+', '-_-'), '=')
            else e.tx_id end
        left join raw_objects r using (raw_object_id)
        left join raw_import_batches b on b.batch_id=r.batch_id
        left join ai_correction_overrides o on o.kind='event' and o.target_id=e.event_id
        where e.source='helium' and (e.fee_asset='HNT' or (e.asset='HNT' and e.event_type in ('fee','transfer'))
            or (json_extract_string(o.original_json, '$.asset')='HNT'
                and json_extract_string(o.original_json, '$.event_type') in ('fee', 'transfer')))
        order by s.account, s.tx, e.event_time, (e.tx_id=s.tx) desc, b.file_hash, r.row_number, e.event_id
        """,
        [list(accounts), list(tx_ids), HASH_PATTERN],
    ).fetchall()
    fee_decisions = confirmed_fee_decision_ids(con, {row[0] for row in rows if row[-2] is not None}) | selected_fee_changes
    groups = defaultdict(list)
    for row in rows:
        item = _evidence(row, normalizer, fee_decisions)
        if item.claimed_fee is not None or item.explicit_fee is not None or item.approved_fee:
            groups[(row[1], row[2])].append(item)
    updates = {}
    conflicts = {}
    resolved = []
    for scope in sorted(scopes):
        events = groups[scope]
        chosen, conflict = _choose(events)
        key = _scope_key(scope)
        if conflict:
            conflicts[key] = json.dumps({"reason": conflict, "event_ids": sorted(e.event_id for e in events)})
        else:
            resolved.append(key)
        for event in events:
            if event.automatic:
                fee = event.claimed_fee if event.event_id == chosen else None
                if fee != event.attached_fee:
                    updates[event.event_id] = fee
    if updates:
        con.execute(
            """update canonical_events e set fee_asset=case when u.fee is null then null else 'HNT' end,
                   fee_quantity=u.fee
               from (select unnest(?::VARCHAR[]) as event_id, unnest(?::DECIMAL(38,18)[]) as fee) u
               where e.event_id=u.event_id""",
            [list(updates), list(updates.values())],
        )
    if resolved:
        con.execute("delete from admin_settings where key in (select unnest(?::VARCHAR[]))", [resolved])
    if conflicts:
        con.execute(
            """insert into admin_settings (key, value_json, updated_at)
               select unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), current_timestamp
               on conflict (key) do update set value_json=excluded.value_json, updated_at=excluded.updated_at
               where admin_settings.value_json is distinct from excluded.value_json""",
            [list(conflicts), list(conflicts.values())],
        )
    return updates


def reconcile_corrections(con, store, changes) -> dict[str, Decimal | None]:
    original_rows = [before for before, _ in changes if before["source"] == "helium"]
    if not original_rows:
        return {}
    ids = {row["event_id"] for row in original_rows}
    fee_changes = {before["event_id"] for before, patch in changes if before["event_id"] in ids
                   and {"fee_asset", "fee_quantity"}.intersection(patch)}
    current = con.execute(
        """select account, tx_id from canonical_events where event_id in (select unnest(?::VARCHAR[]))
             and (fee_asset='HNT' or (asset='HNT' and event_type in ('fee','transfer')))""",
        [list(ids)],
    ).fetchall()
    previous = [(row["account"], row["tx_id"]) for row in original_rows if row["fee_asset"] == "HNT"
                or (row["asset"] == "HNT" and row["event_type"] in {"fee", "transfer"})]
    scopes = {key for account, tx in (*current, *previous) if (key := fee_scope(account, tx)) is not None}
    if not scopes:
        return {}
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    return reconcile(con, scopes, RawNormalizer(store), selected_fee_changes=fee_changes)
