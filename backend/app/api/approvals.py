import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.auth import Principal, require_operator_principal
from app.database.session import get_db
from app.execution.approvals import OperatorApprovalService
from app.schemas.approvals import (
    ApprovalRevocationResponse,
    CreateApprovalRequest,
    OperatorApprovalResponse,
    RevokeApprovalRequest,
)

router = APIRouter(prefix="/runs/{run_id}/effects/{effect_id}/approvals", tags=["approvals"])
_service = OperatorApprovalService()


@router.post("", response_model=OperatorApprovalResponse, status_code=status.HTTP_201_CREATED)
def create_approval(
    run_id: uuid.UUID,
    effect_id: uuid.UUID,
    payload: CreateApprovalRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_operator_principal),
) -> OperatorApprovalResponse:
    """Create an immutable operator decision for an effect."""
    approval = _service.create_approval(
        db,
        run_id=run_id,
        effect_id=effect_id,
        logical_operation_id=payload.logical_operation_id,
        action=payload.action,
        expected_request_hash=payload.expected_request_hash,
        target_logical_operation_id=payload.target_logical_operation_id,
        reason=payload.reason,
        expires_in_seconds=payload.expires_in_seconds,
        principal=principal,
    )
    return OperatorApprovalResponse.model_validate(approval)


@router.post("/{approval_id}/revoke", response_model=ApprovalRevocationResponse)
def revoke_approval(
    run_id: uuid.UUID,
    effect_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload: RevokeApprovalRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_operator_principal),
) -> ApprovalRevocationResponse:
    """Revoke an existing operator decision."""
    revocation = _service.revoke_approval(
        db,
        run_id=run_id,
        effect_id=effect_id,
        approval_id=approval_id,
        reason=payload.reason,
        principal=principal,
    )
    return ApprovalRevocationResponse.model_validate(revocation)


@router.get("/authoritative", response_model=OperatorApprovalResponse | None)
def get_authoritative_approval(
    run_id: uuid.UUID,
    effect_id: uuid.UUID,
    db: Session = Depends(get_db),
    _principal: Principal = Depends(require_operator_principal),
) -> OperatorApprovalResponse | None:
    """Return the current authoritative non-expired decision for an effect."""
    approval = _service.get_authoritative_approval(db, effect_id=effect_id)
    if approval is None or approval.run_id != run_id:
        return None
    return OperatorApprovalResponse.model_validate(approval)


@router.get("", response_model=list[OperatorApprovalResponse])
def list_approvals(
    run_id: uuid.UUID,
    effect_id: uuid.UUID,
    db: Session = Depends(get_db),
    _principal: Principal = Depends(require_operator_principal),
) -> list[OperatorApprovalResponse]:
    """List all immutable approval records for an effect."""
    approvals = _service.list_approvals(db, run_id=run_id, effect_id=effect_id)
    return [OperatorApprovalResponse.model_validate(item) for item in approvals]
