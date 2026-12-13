from __future__ import annotations

from hashlib import sha256
import json

from steuerreport_v2.contracts.passive_staking import PassiveStakingDecision, PassiveStakingReview
from steuerreport_v2.contracts.review import ReviewDecision, ReviewDecisionCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax_time import as_utc, reporting_tax_year


PASSIVE_STAKING_DECISION_TYPE = "private_passive_staking_review"
PASSIVE_STAKING_CLASSIFICATION = "confirmed_private_passive_staking"
WORKFLOW = "api:/api/v1/tax/passive-staking"
STAKING_GROSS_NOTE = (
    "Belegte Bruttozufluesse aus privatem passivem Staking nach § 22 Nr. 3 EStG. "
    "Weitere Leistungen, Werbungskosten und die gemeinsame Jahresfreigrenze separat pruefen."
)


class PassiveStakingReviewError(ValueError):
    pass


class PassiveStakingReviewService:
    def __init__(self, store: DuckDbStore) -> None:
        self.store = store

    def preview(self, event_id: str) -> PassiveStakingReview:
        with self.store.exclusive_access():
            candidate = self._eligible([event_id]).get(event_id)
            if candidate is None:
                raise PassiveStakingReviewError("passive_staking_evidence_incomplete")
            return self._with_decision(candidate, self._latest().get(event_id))

    def record(self, event_id: str, request: PassiveStakingDecision) -> PassiveStakingReview:
        with self.store.exclusive_access():
            current = self.preview(event_id)
            if request.input_sha256 != current.input_sha256:
                raise PassiveStakingReviewError("passive_staking_inputs_changed")
            state = "confirmed" if request.action == "confirm" else "revoked"
            if current.state == state:
                return current
            decision = self.store.add_review_decision(
                ReviewDecisionCreate(
                    decision_type=PASSIVE_STAKING_DECISION_TYPE,
                    scope=f"year:{current.year}:event:{event_id}",
                    title="Privates passives Staking bestätigt"
                    if request.action == "confirm" else "Bestätigung für passives Staking zurückgezogen",
                    rationale=request.rationale,
                    evidence_ref=f"/api/v1/tax/passive-staking/{event_id}",
                    source=WORKFLOW,
                    affected_ids=[event_id],
                    payload={
                        "input_sha256": current.input_sha256,
                        "raw_object_id": current.raw_object_id,
                        "raw_sha256": current.raw_sha256,
                        "gross_eur": str(current.gross_eur),
                        "decision_status": state,
                        "year": current.year,
                    },
                )
            )
            return self._with_decision(current, decision)

    def confirmed(self) -> dict[str, PassiveStakingReview]:
        decisions = {
            event_id: decision
            for event_id, decision in self._latest().items()
            if decision.payload.get("decision_status") == "confirmed"
        }
        return {
            event_id: checked
            for event_id, candidate in self._eligible(list(decisions)).items()
            if (checked := self._with_decision(candidate, decisions[event_id])).state == "confirmed"
        }

    def _latest(self) -> dict[str, ReviewDecision]:
        latest: dict[str, ReviewDecision] = {}
        for decision in self.store.list_review_decisions():
            if (
                decision.decision_type == PASSIVE_STAKING_DECISION_TYPE
                and decision.source == WORKFLOW
                and decision.actor == "user"
                and len(decision.affected_ids) == 1
            ):
                latest.setdefault(decision.affected_ids[0], decision)
        return latest

    @staticmethod
    def _with_decision(
        candidate: PassiveStakingReview, decision: ReviewDecision | None
    ) -> PassiveStakingReview:
        if decision is None:
            return candidate
        if decision.payload.get("input_sha256") != candidate.input_sha256:
            state = "stale"
        elif decision.payload.get("decision_status") == "confirmed":
            state = "confirmed"
        else:
            state = "revoked"
        return candidate.model_copy(update={"state": state, "decision_id": decision.decision_id})

    def _eligible(self, event_ids: list[str]) -> dict[str, PassiveStakingReview]:
        if not event_ids:
            return {}
        # In diesem Pfad muss der dokumentierte EUR-Zufluss den tatsächlich
        # gebuchten Anschaffungskosten des eindeutigen Ursprungsloses entsprechen.
        with self.store.connect() as con:
            rows = con.execute(
                """
                select e.event_id, e.event_time, e.source, e.source_ref, e.asset,
                       e.quantity, e.quote_quantity, e.tx_id, e.wallet, e.account,
                       raw.raw_object_id, raw.payload_json, batch.file_hash
                from canonical_events e
                join raw_objects raw on raw.raw_object_id = e.raw_object_id
                join raw_import_batches batch on batch.batch_id = raw.batch_id
                join tax_lots lot on lot.source_event_id = e.event_id
                where e.event_id in (select unnest(?))
                  and e.event_type = 'staking'
                  and e.quantity > 0
                  and upper(e.quote_asset) = 'EUR'
                  and e.quote_quantity > 0
                  and lot.asset = e.asset
                  and lot.acquired_at = e.event_time
                  and lot.quantity_total = e.quantity
                  and lot.cost_basis_eur_total = e.quote_quantity
                  and (select count(*) from tax_lots where source_event_id = e.event_id) = 1
                  and not exists (
                      select 1 from canonical_events other
                      where other.raw_object_id = raw.raw_object_id
                        and other.event_type = 'staking' and other.quantity > 0
                        and other.event_id <> e.event_id
                  )
                """,
                [event_ids],
            ).fetchall()
        return {str(row[0]): self._candidate(row) for row in rows}

    @staticmethod
    def _candidate(row: tuple) -> PassiveStakingReview:
        event_id, event_time, _, _, asset, quantity, gross_eur, _, _, _, raw_id, raw_payload, _ = row
        raw_sha256 = sha256(raw_payload.encode("utf-8")).hexdigest()
        bound_fields = (*row[:11], raw_sha256, row[-1])
        encoded = json.dumps(bound_fields, ensure_ascii=False, default=str, separators=(",", ":"))
        return PassiveStakingReview(
            event_id=event_id,
            event_time_utc=as_utc(event_time),
            year=reporting_tax_year(event_time),
            asset=asset,
            quantity=quantity,
            gross_eur=gross_eur,
            raw_object_id=raw_id,
            raw_sha256=raw_sha256,
            input_sha256=sha256(encoded.encode("utf-8")).hexdigest(),
        )
