import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.simulator_adapter import SimulatorAdapter
from app.database.models import AssertionResult, Effect, EffectStatus
from app.journals.service import EventJournal, _assert_lease_ownership


class CorrectnessEngine:
    """Evaluates invariants against actual external simulator state."""

    def evaluate_exact_resource_count(
        self,
        *,
        db: Session,
        run_id: uuid.UUID,
        adapter: SimulatorAdapter,
        event_journal: EventJournal,
        assertions_config: dict[str, Any],
        expected_worker_id: uuid.UUID | None = None,
        expected_lease_generation: int | None = None,
    ) -> AssertionResult:
        """Inspect simulator state and verify exact_resource_count invariant."""
        expected_count = int(assertions_config.get("expected_resource_count", 1))
        external_state = adapter.inspect_external_state()
        actual_count = int(external_state["resource_count"])
        passed = actual_count == expected_count

        effects = db.scalars(select(Effect).where(Effect.run_id == run_id)).all()
        actual_resource_ids = [
            str(r["id"]) for r in external_state.get("resources", [])
        ]
        confirmed_resource_ids = [
            str(e.external_resource_id)
            for e in effects
            if e.status == EffectStatus.CONFIRMED.value
            and e.external_resource_id is not None
        ]
        confirmed_set = set(confirmed_resource_ids)
        unclaimed_resource_ids = [
            rid for rid in actual_resource_ids if rid not in confirmed_set
        ]

        evidence = {
            "actual_resource_ids": actual_resource_ids,
            "confirmed_resource_ids": confirmed_resource_ids,
            "unclaimed_resource_ids": unclaimed_resource_ids,
            "effect_ids": [str(e.id) for e in effects],
            "unknown_effect_ids": [
                str(e.id) for e in effects if e.status == EffectStatus.UNKNOWN.value
            ],
            "confirmed_effect_ids": [
                str(e.id) for e in effects if e.status == EffectStatus.CONFIRMED.value
            ],
            "idempotency_record_count": external_state.get("idempotency_record_count", 0),
        }

        result = AssertionResult(
            run_id=run_id,
            assertion_name="exact_resource_count",
            passed=passed,
            expected={"count": expected_count},
            actual=external_state,
            evidence=evidence,
        )
        db.add(result)
        _assert_lease_ownership(
            db, run_id, expected_worker_id, expected_lease_generation
        )
        db.commit()
        db.refresh(result)

        event_journal.record(
            "ASSERTION_EVALUATED",
            {
                "assertion_id": str(result.id),
                "assertion_name": "exact_resource_count",
                "passed": passed,
                "expected_count": expected_count,
                "actual_count": actual_count,
            },
        )
        return result
