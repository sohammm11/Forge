from datetime import datetime, timedelta, timezone
import uuid

from fastapi import HTTPException, status
from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.database.models import (
    ApprovalRevocation,
    ApprovalSupersession,
    Effect,
    EffectStatus,
    OperatorApproval,
    Run,
)


class OperatorApprovalService:
    """Manages immutable operator decisions, supersessions, revocations, and resolution."""

    def create_approval(
        self,
        db: Session,
        *,
        run_id: uuid.UUID,
        effect_id: uuid.UUID,
        logical_operation_id: uuid.UUID,
        action: str,
        expected_request_hash: str | None,
        target_logical_operation_id: uuid.UUID | None,
        reason: str,
        expires_in_seconds: int,
        principal: Principal,
    ) -> OperatorApproval:
        """Create an immutable operator decision, superseding any prior authoritative one."""
        if principal.actor_type != "human_operator":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only human operators may create approvals.",
            )

        run = db.execute(
            select(Run).where(Run.id == run_id).with_for_update()
        ).scalar_one_or_none()
        if run is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")

        effect = db.execute(
            select(Effect).where(Effect.id == effect_id).with_for_update()
        ).scalar_one_or_none()
        if effect is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Effect not found.")

        if effect.run_id != run_id or effect.logical_operation_id != logical_operation_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Effect does not belong to the specified run_id and logical_operation_id.",
            )

        if effect.status == EffectStatus.CONFIRMED.value:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="CONFIRMED effects cannot receive operator recovery decisions.",
            )
        if effect.status == EffectStatus.PROPOSED.value and action == "approve_retry":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="PROPOSED effects cannot receive approve_retry.",
            )

        if action == "approve_retry":
            if not expected_request_hash:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="expected_request_hash is required for approve_retry.",
                )
            if target_logical_operation_id is None:
                if effect.request_hash is None or expected_request_hash != effect.request_hash:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="expected_request_hash must match non-null effect.request_hash for same-operation retry.",
                    )
            else:
                if target_logical_operation_id == logical_operation_id:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="Corrected-payload approval must specify a new target_logical_operation_id.",
                    )
                existing_op = db.execute(
                    select(Effect.id).where(
                        Effect.run_id == run_id,
                        Effect.logical_operation_id == target_logical_operation_id,
                    )
                ).scalar_one_or_none()
                if existing_op is not None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="target_logical_operation_id is already used by another Effect in this run.",
                    )
        else:
            if expected_request_hash is not None or target_logical_operation_id is not None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"expected_request_hash and target_logical_operation_id are not allowed for {action}.",
                )

        prior = self._get_authoritative_approval_locked(db, effect_id=effect_id)
        now_db = db.execute(select(func.now())).scalar_one()
        expires_at = now_db + timedelta(seconds=expires_in_seconds)

        approval = OperatorApproval(
            id=uuid.uuid4(),
            run_id=run_id,
            effect_id=effect_id,
            logical_operation_id=logical_operation_id,
            action=action,
            expected_request_hash=expected_request_hash,
            target_logical_operation_id=target_logical_operation_id,
            actor_id=principal.actor_id,
            actor_type=principal.actor_type,
            reason=reason,
            expires_at=expires_at,
        )
        db.add(approval)
        db.flush()

        if prior is not None:
            supersession = ApprovalSupersession(
                id=uuid.uuid4(),
                run_id=run_id,
                effect_id=effect_id,
                approval_id=prior.id,
                superseded_by_approval_id=approval.id,
                actor_id=principal.actor_id,
            )
            db.add(supersession)

        db.commit()
        db.refresh(approval)
        return approval

    def revoke_approval(
        self,
        db: Session,
        *,
        run_id: uuid.UUID,
        effect_id: uuid.UUID,
        approval_id: uuid.UUID,
        reason: str,
        principal: Principal,
    ) -> ApprovalRevocation:
        """Revoke an existing operator approval if not already superseded or revoked."""
        if principal.actor_type != "human_operator":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only human operators may revoke approvals.",
            )

        run = db.execute(
            select(Run).where(Run.id == run_id).with_for_update()
        ).scalar_one_or_none()
        if run is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")

        effect = db.execute(
            select(Effect).where(Effect.id == effect_id, Effect.run_id == run_id).with_for_update()
        ).scalar_one_or_none()
        if effect is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Effect not found for run.")

        approval = db.execute(
            select(OperatorApproval)
            .where(
                OperatorApproval.id == approval_id,
                OperatorApproval.run_id == run_id,
                OperatorApproval.effect_id == effect_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if approval is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")

        already_superseded = db.execute(
            select(ApprovalSupersession.id).where(ApprovalSupersession.approval_id == approval_id)
        ).scalar_one_or_none()
        if already_superseded is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval has already been superseded.",
            )

        already_revoked = db.execute(
            select(ApprovalRevocation.id).where(ApprovalRevocation.approval_id == approval_id)
        ).scalar_one_or_none()
        if already_revoked is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval has already been revoked.",
            )

        revocation = ApprovalRevocation(
            id=uuid.uuid4(),
            approval_id=approval_id,
            actor_id=principal.actor_id,
            reason=reason,
        )
        db.add(revocation)
        db.commit()
        db.refresh(revocation)
        return revocation

    def get_authoritative_approval(
        self,
        db: Session,
        *,
        effect_id: uuid.UUID,
    ) -> OperatorApproval | None:
        """Resolve the current authoritative non-expired decision for an effect using DB time."""
        return db.execute(
            select(OperatorApproval)
            .where(
                OperatorApproval.effect_id == effect_id,
                ~exists(
                    select(ApprovalSupersession.id).where(
                        ApprovalSupersession.approval_id == OperatorApproval.id
                    )
                ),
                ~exists(
                    select(ApprovalRevocation.id).where(
                        ApprovalRevocation.approval_id == OperatorApproval.id
                    )
                ),
                OperatorApproval.expires_at >= func.now(),
            )
            .order_by(OperatorApproval.created_at.desc(), OperatorApproval.id.desc())
            .limit(1)
        ).scalar_one_or_none()

    def _get_authoritative_approval_locked(
        self,
        db: Session,
        *,
        effect_id: uuid.UUID,
    ) -> OperatorApproval | None:
        return db.execute(
            select(OperatorApproval)
            .where(
                OperatorApproval.effect_id == effect_id,
                ~exists(
                    select(ApprovalSupersession.id).where(
                        ApprovalSupersession.approval_id == OperatorApproval.id
                    )
                ),
                ~exists(
                    select(ApprovalRevocation.id).where(
                        ApprovalRevocation.approval_id == OperatorApproval.id
                    )
                ),
                OperatorApproval.expires_at >= func.now(),
            )
            .order_by(OperatorApproval.created_at.desc(), OperatorApproval.id.desc())
            .limit(1)
            .with_for_update()
        ).scalar_one_or_none()

    def list_approvals(
        self,
        db: Session,
        *,
        run_id: uuid.UUID,
        effect_id: uuid.UUID,
    ) -> list[OperatorApproval]:
        """List all immutable approval records for an effect."""
        return list(
            db.execute(
                select(OperatorApproval)
                .where(
                    OperatorApproval.run_id == run_id,
                    OperatorApproval.effect_id == effect_id,
                )
                .order_by(OperatorApproval.created_at.asc(), OperatorApproval.id.asc())
            ).scalars().all()
        )
