"""Nachweisgebundener Import einer Pionex → Crypto.com → Binance-Route.

Ein Paket enthält drei transkribierte Detailbelege. Der darauf berechnete
Prüfwert umfasst auch die beiden Blockauszüge, die ursprünglichen Importzeilen
und die Kursoriginale. Die wirtschaftliche Sicht ist aus den Rohdaten wiederholbar.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers.cryptocom_evidence import (
    FORMAT, SOURCE, SHA, ChainProof, Quote, Receipt, digest, one, original, quote,
    read_chains, read_receipt, require, utc,
)


def _same(event: CanonicalEventCreate, expected: CanonicalEventCreate) -> bool:
    def values(item):
        return {**item.model_dump(exclude={"event_id"}), "event_time": utc(item.event_time)}
    return values(event) == values(expected)


class Anchor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: str
    file_hash: str
    row_number: int
    payload_sha256: SHA
    event: CanonicalEventCreate


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt: Receipt
    receipt_sha256: SHA
    # „chain“ bezeichnet in der Token-Zuordnung ausschließlich ein einzelnes Netzwerk.
    chain_proof: ChainProof
    funding: Anchor
    credit: Anchor
    mirror: Anchor
    opening: Anchor
    funding_price: Quote
    spent_price: Quote
    received_price: Quote
    withdrawal_price: Quote

    def raw_payload(self) -> str:
        # Der bestehende Rohbeleg-Vertrag erlaubt skalare Spalten. Die
        # Detailansichten bleiben einzeln lesbar, Bindungen sind JSON-Text.
        columns = self.receipt.model_dump(mode="json")
        for key, value in self.model_dump(mode="json", exclude={"receipt"}).items():
            columns[key] = json.dumps(value, sort_keys=True, separators=(",", ":")) if isinstance(value, dict) else value
        return json.dumps(columns, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_payload(cls, payload: str) -> Route:
        columns = json.loads(payload)
        receipt = {key: columns.pop(key) for key in Receipt.model_fields}
        receipt_sha256 = columns.pop("receipt_sha256")
        return cls(receipt=receipt, receipt_sha256=receipt_sha256,
                   **{key: json.loads(value) for key, value in columns.items()})

    def fingerprint(self) -> str:
        return digest(self.raw_payload().encode())

    def anchors(self) -> tuple[Anchor, ...]:
        return self.funding, self.credit, self.mirror, self.opening

    def projected(self) -> tuple[CanonicalEventCreate, ...]:
        r = self.receipt
        # Der Pionex-Abgang ist brutto. Der Spot-Kontoauszug bestätigt die
        # Binance-Einzahlung. Der vorläufige EUR-Zugang wird zum reinen Beleg.
        outgoing = self.funding.event.model_copy(update={"quantity": -r.deposited, "fee_asset": r.token})
        incoming = self.credit.event.model_copy(update={"account": self.mirror.event.account})
        evidence = [
            item.event.model_copy(update={
                "event_type": "unknown", "quantity": Decimal(0), "quote_asset": None,
                "quote_quantity": None, "tx_id": None,
                "source_ref": f"{FORMAT}:{role}:{self.chain_proof.btc_tx}",
            }) for item, role in ((self.mirror, "mirror"), (self.opening, "superseded"))
        ]
        return outgoing, incoming, *evidence

    def events(self, raw_id: str) -> list[CanonicalEventCreate]:
        r = self.receipt
        shared = dict(source=SOURCE, account=f"crypto.com:{r.account}", raw_object_id=raw_id)
        return [
            CanonicalEventCreate(**shared, event_type="transfer", asset=r.token, quantity=r.deposited,
                                 event_time=utc(r.deposit_at), tx_id=self.chain_proof.eth_tx, source_ref=r.deposit_image),
            CanonicalEventCreate(**shared, event_type="trade", asset="BTC", quantity=r.received_btc,
                                 quote_asset=r.token, quote_quantity=r.spent, event_time=utc(r.swap_at),
                                 source_ref=r.swap_image),
            CanonicalEventCreate(**shared, event_type="transfer", asset="BTC", quantity=-r.sent_btc,
                                 fee_asset="BTC", fee_quantity=r.fee_btc, event_time=utc(r.withdrawal_at),
                                 tx_id=self.chain_proof.btc_tx, source_ref=r.withdrawal_image),
        ]


@dataclass(frozen=True)
class ActiveRoute:
    record: Route
    funding: CanonicalEvent
    deposit: CanonicalEvent
    trade: CanonicalEvent
    withdrawal: CanonicalEvent
    credit: CanonicalEvent

    def observations(self):
        r = self.record
        return ((self.funding, r.funding_price), (self.trade, r.spent_price),
                (self.trade, r.received_price), (self.withdrawal, r.withdrawal_price))


def _anchors(store, con, receipt: Receipt, chain: ChainProof) -> tuple[Anchor, ...]:
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    normalizer = RawNormalizer(store)
    rows = con.execute("""
        select b.source, b.filename, b.file_hash, b.batch_id, b.connection_id,
               r.row_number, r.raw_object_id, r.payload_json
        from raw_objects r join raw_import_batches b using (batch_id)
        where (b.source='pionex' and lower(json_extract_string(r.payload_json, '$.txid'))=?)
           or (b.source='manual-csv' and lower(json_extract_string(r.payload_json, '$.source_ref'))=?)
           or (b.source='binance' and (
               lower(json_extract_string(r.payload_json, '$.TXID'))=? or
               (json_extract_string(r.payload_json, '$.Operation')='Deposit'
                and json_extract_string(r.payload_json, '$.Coin')='BTC'
                and try_cast(json_extract_string(r.payload_json, '$.Change') as decimal(38,18))=?)))
    """, [chain.eth_tx, chain.btc_tx, chain.btc_tx, receipt.sent_btc]).fetchall()
    groups: dict[str, list[Anchor]] = {"funding": [], "credit": [], "mirror": [], "opening": []}
    for source, filename, file_hash, batch_id, connection, number, raw_id, payload in rows:
        row = json.loads(payload)
        zone = normalizer._timezone_from_text(filename or "") if source == "binance" else None
        event = normalizer._row_to_event(source, raw_id, row, default_timezone=zone)
        require(event is not None and event.event_type == "transfer" and connection is None
                and file_hash and file_hash.startswith("sha256:") and number is not None,
                "Kontobindung oder Originalzeile unklar.")
        if source == "pionex":
            role = "funding"
            require(row["tx_type"] == "WITHDRAW" and row["coin"] == receipt.token
                    and event.account == "pionex" and event.asset == receipt.token
                    and event.fee_quantity and event.fee_quantity > 0
                    and event.fee_quantity == Decimal(row["fee"]) and event.fee_asset in (None, event.asset)
                    and -event.quantity == Decimal(row["amount"]) == receipt.deposited + event.fee_quantity
                    and event.tx_id.lower() == chain.eth_tx, "Pionex-Brutto, Gebühr oder TXID weicht ab.")
        elif source == "manual-csv":
            role = "opening"
            require((filename or "").startswith("btc_opening_deposit_lots_") and row["type"] == "deposit"
                    and event.account == "binance" and event.quote_asset == "EUR"
                    and event.quote_quantity and event.quote_quantity > 0,
                    "Die Referenz ist kein ersetzbares Binance-Ersatzlos.")
        elif row.get("TXID"):
            role = "credit"
            require(zone and row["Status"] == "Completed" and row["Network"] == "BTC"
                    and row["Address"] == receipt.destination and event.account == "binance"
                    and event.tx_id.lower() == chain.btc_tx
                    and file_hash.split("#")[0] == "sha256:" + receipt.binance_deposit_file,
                    "Binance-Einzahlung passt nicht zum Auszahlungsbeleg.")
        else:
            role = "mirror"
            require(zone and event.account == "Spot" and row.get("User ID") and not event.tx_id,
                    "Binance-Kontospiegel ist nicht eindeutig.")
        if role != "funding":
            require(event.asset == "BTC" and event.quantity == receipt.sent_btc and not event.fee_quantity,
                    "Abweichende BTC-Nettoeinzahlung oder weitere Gebühr.")
        if role != "opening":
            require(not event.quote_asset and event.quote_quantity is None, "Transfer mit zusätzlichem Gegenwert.")
        groups[role].append(Anchor(batch_id=batch_id, file_hash=file_hash, row_number=number,
                                   payload_sha256=digest(payload.encode()), event=event))
    funding = one(groups["funding"], "Pionex-Auszahlung")
    credit = one(groups["credit"], "Binance-Einzahlung")
    opening = one(groups["opening"], "Ersatzlos mit TXID")
    mirror = one((a for a in groups["mirror"]
                  if abs(utc(a.event.event_time) - utc(credit.event.event_time)) <= timedelta(minutes=2)),
                 "Zeitnaher Spot-Kontospiegel")
    require(mirror.file_hash.split("#")[0] == "sha256:" + receipt.binance_statement_file,
            "Abweichender Spot-Kontoauszug.")
    require(utc(funding.event.event_time) <= chain.eth_at <= receipt.deposit_at
            and receipt.deposit_at - utc(funding.event.event_time) <= timedelta(hours=24)
            and receipt.withdrawal_at <= chain.btc_at <= utc(credit.event.event_time)
            and utc(credit.event.event_time) - receipt.withdrawal_at <= timedelta(hours=24),
            "Reihenfolge oder Zeitabstand der Transfers unplausibel.")
    return funding, credit, mirror, opening


def _check_bound_rows(con, route: Route) -> None:
    anchors = route.anchors()
    rows = con.execute("""
        select r.raw_object_id, b.batch_id, b.source, b.file_hash, r.row_number, sha256(r.payload_json)
        from raw_objects r join raw_import_batches b using(batch_id)
        where r.raw_object_id in (select unnest(?)) and b.connection_id is null
    """, [[a.event.raw_object_id for a in anchors]]).fetchall()
    require(len(rows) == 4 and set(rows) == {
        (a.event.raw_object_id, a.batch_id, a.event.source, a.file_hash, a.row_number, a.payload_sha256)
        for a in anchors
    }, "Gebundene Importzeile fehlt oder wurde verändert.")


def records(con) -> list[tuple[str, str, Route]]:
    result = []
    for batch_id, raw_id, file_hash, payload in con.execute("""
            select b.batch_id, r.raw_object_id, b.file_hash, r.payload_json
            from raw_import_batches b left join raw_objects r using (batch_id)
            where b.source=? order by b.batch_id""", [SOURCE]).fetchall():
        require(payload and file_hash == "sha256:" + digest(payload.encode()), "Ungültiger Beleg-Hash.")
        route = Route.from_payload(payload)
        require(file_hash == "sha256:" + route.fingerprint(), "Inkonsistentes Belegformat.")
        _check_bound_rows(con, route)
        result.append((batch_id, raw_id, route))
    return result


def active_routes(store: DuckDbStore, events: list[CanonicalEvent]) -> list[ActiveRoute]:
    if not any(event.source == SOURCE for event in events):
        return []
    with store.connect() as con:
        stored = records(con)
    return _match_routes(stored, events)


def _match_routes(stored: list[tuple[str, str, Route]], events: list[CanonicalEvent]) -> list[ActiveRoute]:
    wanted = {a.event.raw_object_id for _, _, route in stored for a in route.anchors()}
    wanted.update(raw_id for _, raw_id, _ in stored)
    found: dict[str, list[CanonicalEvent]] = {}
    for event in events:
        if event.raw_object_id in wanted or event.source == SOURCE:
            found.setdefault(event.raw_object_id, []).append(event)
    result = []
    for _, raw_id, route in stored:
        projected = [one(found.pop(event.raw_object_id, []), "Gegenbuchung") for event in route.projected()]
        require(all(_same(x, y) for x, y in zip(projected, route.projected(), strict=True)),
                "Gegenbuchung wurde nachträglich verändert.")
        linked = found.pop(raw_id, [])
        require(len(linked) == 3, "Unvollständige Crypto.com-Buchungen.")
        deposit, trade, withdrawal = [
            one((item for item in linked if _same(item, expected)), "Detailbuchung")
            for expected in route.events(raw_id)
        ]
        result.append(ActiveRoute(route, projected[0], deposit, trade, withdrawal, projected[1]))
    require(not found, "Nicht zugeordnete Crypto.com-Buchung.")
    return result


def _require_current(con, expected: list[CanonicalEventCreate]) -> list[CanonicalEvent]:
    raw_ids = [item.raw_object_id for item in expected]
    rows = con.execute("""
        select e.* from canonical_events e where e.raw_object_id in (select unnest(?))
    """, [raw_ids])
    names = [col[0] for col in rows.description]
    events = [CanonicalEvent.model_validate(dict(zip(names, row, strict=True))) for row in rows.fetchall()]
    require(len(events) == len(expected) and all(sum(_same(e, item) for e in events) == 1 for item in expected),
            "Aktive Buchungen passen nicht zu den Originalen.")
    require(not con.execute("""
        select 1 from ai_correction_overrides where kind='event' and target_id in (select unnest(?)) limit 1
    """, [[event.event_id for event in events]]).fetchone(), "Vorhandene Korrektur zuerst prüfen.")
    return events


def receipt_price_bindings(con) -> list[tuple[str, str]]:
    """Nur die im selben Datenstand geprüften Paare aus Buchung und Kurs zulassen."""
    stored = records(con)
    if not stored:
        return []
    expected = [entry for _, raw_id, route in stored for entry in (*route.projected(), *route.events(raw_id))]
    events = _require_current(con, expected)
    return [
        (event.event_id, observation.snapshot()[0].asset)
        for route in _match_routes(stored, events)
        for event, observation in route.observations()
    ]


def _prepare(store: DuckDbStore, con, directory: Path) -> tuple[Route, str | None]:
    r = read_receipt(directory)
    chain = read_chains(directory, r)
    funding, credit, mirror, opening = _anchors(store, con, r, chain)
    route = Route(
        receipt=r, receipt_sha256=digest(original(directory, "receipt.json")), chain_proof=chain,
        funding=funding, credit=credit, mirror=mirror, opening=opening,
        funding_price=quote(directory, r.token, funding.event.event_time),
        spent_price=quote(directory, r.token, r.swap_at), received_price=quote(directory, "BTC", r.swap_at),
        withdrawal_price=quote(directory, "BTC", r.withdrawal_at),
    )
    _check_bound_rows(con, route)
    current = None
    ids = {a.event.raw_object_id for a in route.anchors()}
    for batch_id, raw_id, other in records(con):
        if route.fingerprint() == other.fingerprint():
            _require_current(con, [*route.projected(), *route.events(raw_id)])
            current = batch_id
        else:
            require(not ids.intersection(a.event.raw_object_id for a in other.anchors())
                    and r.swap_image != other.receipt.swap_image and chain.btc_tx != other.chain_proof.btc_tx
                    and chain.eth_tx != other.chain_proof.eth_tx, "Widerspruch zu einem bereits importierten Paket.")
    if not current:
        _require_current(con, [a.event for a in route.anchors()])
    # Ein weiteres Konto oder ein zweiter Import mit derselben Transaktion
    # darf nicht anhand des Tickers und Betrags stillschweigend verschwinden.
    require(not con.execute("""
        select 1 from canonical_events where lower(tx_id) in (?, ?) and source<>?
        and (raw_object_id is null or raw_object_id not in (select unnest(?))) limit 1
    """, [chain.eth_tx, chain.btc_tx, SOURCE, list(ids)]).fetchone(), "Weitere Gegenbuchung mit gleicher TXID.")
    return route, current


def preview(store: DuckDbStore, directory: Path) -> tuple[Route, str | None]:
    with store.read_existing_snapshot() as snapshot, snapshot.connect() as con:
        return _prepare(snapshot, con, directory)


def apply(store: DuckDbStore, directory: Path, expected_digest: str) -> tuple[str, bool]:
    """Rohbeleg und alle sieben kanonischen Zeilen werden gemeinsam ersetzt oder verworfen."""
    with store.exclusive_access(), store.connect() as con:
        con.execute("begin transaction")
        try:
            route, current = _prepare(store, con, directory)
            require(expected_digest == route.fingerprint(), "Vorschau veraltet. Belege erneut prüfen.")
            if current:
                con.execute("rollback")
                return current, False
            batch_id, raw_id = str(uuid4()), str(uuid4())
            now = datetime.now(timezone.utc)
            con.execute("""insert into raw_import_batches
                (batch_id,source,filename,file_hash,status,created_at,import_context_json)
                values (?, ?, 'receipt.json', ?, 'normalized', ?, ?)""",
                [batch_id, SOURCE, "sha256:" + expected_digest, now, json.dumps({"format": FORMAT})])
            con.execute("""insert into raw_objects (raw_object_id,batch_id,row_number,payload_json,created_at)
                           values (?,?,1,?,?)""", [raw_id, batch_id, route.raw_payload(), now])
            con.execute("delete from canonical_events where raw_object_id in (select unnest(?))",
                        [[a.event.raw_object_id for a in route.anchors()]])
            expected = [*route.projected(), *route.events(raw_id)]
            store._insert_canonical_events(con, expected)
            _require_current(con, expected)
            con.execute("commit")
            return batch_id, True
        except Exception:
            con.execute("rollback")
            raise


def replay_bundle(store: DuckDbStore, batch_id: str) -> list[CanonicalEvent]:
    with store.exclusive_access(), store.connect() as con:
        con.execute("begin transaction")
        try:
            _, raw_id, route = one((item for item in records(con) if item[0] == batch_id), "Belegpaket")
            expected = route.events(raw_id)
            _require_current(con, expected)
            store._delete_canonical_events_for_batch(con, batch_id)
            events = store._insert_canonical_events(con, expected)
            con.execute("commit")
            return events
        except Exception:
            con.execute("rollback")
            raise


def replay_rules(con, batch_id: str) -> dict[str, tuple[CanonicalEventCreate, CanonicalEventCreate]]:
    return {
        a.event.raw_object_id: (a.event, new)
        for _, _, route in records(con)
        for a, new in zip(route.anchors(), route.projected(), strict=True)
        if a.batch_id == batch_id
    }


def replay_originals(store: DuckDbStore, batch_id: str, payloads, rules) -> list[CanonicalEvent]:
    raw_ids = [event.raw_object_id for event in payloads]
    require(all(raw_ids.count(key) == 1 for key in rules), "Originalzeile konnte nicht reproduziert werden.")
    result = []
    for event in payloads:
        if event.raw_object_id in rules:
            before, after = rules[event.raw_object_id]
            require(_same(event, before), "Abweichung bei der erneuten Normalisierung.")
            event = after
        result.append(event)
    with store.exclusive_access(), store.connect() as con:
        con.execute("begin transaction")
        try:
            require(replay_rules(con, batch_id) == rules, "Zuordnung wurde parallel geändert.")
            store._delete_canonical_events_for_batch(con, batch_id)
            events = store._insert_canonical_events(con, result)
            con.execute("commit")
            return events
        except Exception:
            con.execute("rollback")
            raise


def before_delete(store: DuckDbStore, con, batch_id: str) -> None:
    for receipt_id, raw_id, route in records(con):
        require(batch_id not in {a.batch_id for a in route.anchors()},
                "Das verknüpfte Crypto.com-Paket muss zuerst entfernt werden.")
        if receipt_id != batch_id:
            continue
        _require_current(con, [*route.projected(), *route.events(raw_id)])
        con.execute("delete from canonical_events where raw_object_id in (select unnest(?))",
                    [[a.event.raw_object_id for a in route.anchors()]])
        store._insert_canonical_events(con, [a.event for a in route.anchors()])
