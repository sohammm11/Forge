import hashlib
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import check_database_connection, get_db
from app.models import SimIdempotencyRecord, SimResource, SimRunFence
from app.schemas import (
    CreateResourceRequest,
    ExternalStateResponse,
    IdempotencyLookupResponse,
    IdempotencyRecordSnapshot,
    ResetResponse,
    ResourceResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _enforce_lease_fence(db: Session, run_id: UUID, generation: int) -> int:
    """Atomically advance max_generation for run_id or reject stale generation with 409."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    fence_stmt = (
        pg_insert(SimRunFence)
        .values(run_id=run_id, max_generation=generation)
        .on_conflict_do_update(
            index_elements=[SimRunFence.run_id],
            set_={
                "max_generation": func.greatest(
                    SimRunFence.max_generation, generation
                ),
                "updated_at": func.now(),
            },
        )
        .returning(SimRunFence.max_generation)
    )
    current_max = db.scalar(fence_stmt)
    if current_max is not None and generation < current_max:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Stale lease generation {generation} rejected; "
                f"current generation is {current_max}"
            ),
        )
    return int(current_max) if current_max is not None else generation


def _require_run_id(
    x_forge_run_id: str | None = Header(default=None, alias="X-Forge-Run-Id"),
) -> UUID:
    """Require and validate the X-Forge-Run-Id UUID header for run-scoped isolation."""
    if x_forge_run_id is None or not x_forge_run_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing X-Forge-Run-Id header",
        )
    try:
        return UUID(x_forge_run_id.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Malformed X-Forge-Run-Id header; expected UUID",
        ) from exc


@router.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    """Verify simulator application and PostgreSQL database connectivity."""
    try:
        check_database_connection()
    except SQLAlchemyError as exc:
        logger.exception("Simulator database health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok", "database": "connected"}


def _hash_create_payload(payload: CreateResourceRequest) -> str:
    """Compute a deterministic SHA-256 hash of the resource creation payload."""
    canonical = json.dumps(
        {"resource_type": payload.resource_type.strip(), "data": payload.data},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@router.post(
    "/resources",
    response_model=ResourceResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["resources"],
)
def create_resource(
    payload: CreateResourceRequest,
    response: Response,
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
    x_forge_lease_generation: int | None = Header(
        default=None, alias="X-Forge-Lease-Generation", ge=1
    ),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
    ),
) -> ResourceResponse:
    """Create a simulated external resource with optional Idempotency-Key deduplication."""
    if x_forge_lease_generation is not None:
        _enforce_lease_fence(db, run_id, x_forge_lease_generation)

    if idempotency_key is None:
        resource = SimResource(
            run_id=run_id,
            resource_type=payload.resource_type,
            data=payload.data,
        )
        db.add(resource)
        db.commit()
        db.refresh(resource)
        return ResourceResponse.model_validate(resource)

    payload_hash = _hash_create_payload(payload)

    # Fast path: key already exists in this run
    existing = db.scalar(
        select(SimIdempotencyRecord).where(
            SimIdempotencyRecord.run_id == run_id,
            SimIdempotencyRecord.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.request_hash != payload_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key reused with a different request payload",
            )
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
        return ResourceResponse.model_validate(existing.resource)

    # Concurrency-safe path using a savepoint + PostgreSQL composite unique constraint
    try:
        with db.begin_nested():
            resource = SimResource(
                run_id=run_id,
                resource_type=payload.resource_type,
                data=payload.data,
            )
            db.add(resource)
            db.flush()

            record = SimIdempotencyRecord(
                run_id=run_id,
                idempotency_key=idempotency_key,
                request_hash=payload_hash,
                resource_id=resource.id,
                response_status=status.HTTP_201_CREATED,
            )
            db.add(record)
            db.flush()
    except IntegrityError:
        # Another concurrent request in this run won the unique constraint race
        winner = db.scalar(
            select(SimIdempotencyRecord).where(
                SimIdempotencyRecord.run_id == run_id,
                SimIdempotencyRecord.idempotency_key == idempotency_key,
            )
        )
        if winner is None:
            raise
        if winner.request_hash != payload_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key reused with a different request payload",
            )
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
        return ResourceResponse.model_validate(winner.resource)

    db.commit()
    db.refresh(resource)
    return ResourceResponse.model_validate(resource)


@router.get("/resources", response_model=list[ResourceResponse], tags=["resources"])
def list_resources(
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
) -> list[ResourceResponse]:
    """List all simulated external resources for the specified run in creation order."""
    rows = db.scalars(
        select(SimResource)
        .where(SimResource.run_id == run_id)
        .order_by(SimResource.created_at.asc())
    ).all()
    return [ResourceResponse.model_validate(r) for r in rows]


@router.get("/resources/{resource_id}", response_model=ResourceResponse, tags=["resources"])
def get_resource(
    resource_id: UUID,
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
) -> ResourceResponse:
    """Retrieve a single simulated external resource by ID within the specified run."""
    resource = db.scalar(
        select(SimResource).where(
            SimResource.id == resource_id,
            SimResource.run_id == run_id,
        )
    )
    if resource is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found",
        )
    return ResourceResponse.model_validate(resource)


@router.get(
    "/admin/idempotency/{idempotency_key}",
    response_model=IdempotencyLookupResponse,
    tags=["admin"],
)
def lookup_idempotency_record(
    idempotency_key: str,
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
) -> IdempotencyLookupResponse:
    """Direct lookup of an Idempotency-Key within run_id for reconciliation."""
    max_fence = db.scalar(
        select(SimRunFence.max_generation).where(SimRunFence.run_id == run_id)
    )
    row = db.execute(
        select(
            SimIdempotencyRecord,
            SimResource.id,
            SimResource.run_id,
        )
        .outerjoin(
            SimResource,
            (SimResource.id == SimIdempotencyRecord.resource_id)
            & (SimResource.run_id == SimIdempotencyRecord.run_id),
        )
        .where(
            SimIdempotencyRecord.run_id == run_id,
            SimIdempotencyRecord.idempotency_key == idempotency_key,
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "message": "Idempotency record not found",
                "run_id": str(run_id),
                "max_fence_generation": max_fence,
            },
        )
    rec, res_id, res_run_id = row
    return IdempotencyLookupResponse(
        run_id=run_id,
        idempotency_key=rec.idempotency_key,
        request_hash=rec.request_hash,
        resource_id=rec.resource_id,
        resource_exists=res_id is not None,
        resource_run_id=res_run_id,
        max_fence_generation=max_fence,
    )


@router.get("/admin/state", response_model=ExternalStateResponse, tags=["admin"])
def inspect_external_state(
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
) -> ExternalStateResponse:
    """Experimental inspection endpoint returning true simulator state for the specified run."""
    total_resources = (
        db.scalar(
            select(func.count())
            .select_from(SimResource)
            .where(SimResource.run_id == run_id)
        )
        or 0
    )
    resources = db.scalars(
        select(SimResource)
        .where(SimResource.run_id == run_id)
        .order_by(SimResource.created_at.asc(), SimResource.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    idemp_count = (
        db.scalar(
            select(func.count())
            .select_from(SimIdempotencyRecord)
            .where(SimIdempotencyRecord.run_id == run_id)
        )
        or 0
    )
    idemp_rows = db.execute(
        select(SimIdempotencyRecord, SimResource.id, SimResource.run_id)
        .outerjoin(
            SimResource,
            (SimResource.id == SimIdempotencyRecord.resource_id)
            & (SimResource.run_id == SimIdempotencyRecord.run_id),
        )
        .where(SimIdempotencyRecord.run_id == run_id)
        .order_by(SimIdempotencyRecord.created_at.asc(), SimIdempotencyRecord.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    max_fence = db.scalar(
        select(SimRunFence.max_generation).where(SimRunFence.run_id == run_id)
    )
    total_records = max(int(total_resources), int(idemp_count))
    has_more = (offset + limit) < total_records
    return ExternalStateResponse(
        run_id=run_id,
        resource_count=int(total_resources),
        idempotency_record_count=int(idemp_count),
        max_fence_generation=max_fence,
        total_records=total_records,
        has_more=has_more,
        next_offset=(offset + limit) if has_more else None,
        resources=[ResourceResponse.model_validate(r) for r in resources],
        idempotency_records=[
            IdempotencyRecordSnapshot(
                idempotency_key=rec.idempotency_key,
                request_hash=rec.request_hash,
                resource_id=rec.resource_id,
                resource_exists=res_id is not None,
                resource_run_id=res_run_id,
            )
            for rec, res_id, res_run_id in idemp_rows
        ],
    )


@router.post("/admin/fence", tags=["admin"])
def register_lease_fence(
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
    x_forge_lease_generation: int = Header(..., alias="X-Forge-Lease-Generation", ge=1),
    x_forge_admin: str | None = Header(default=None, alias="X-Forge-Admin"),
) -> dict[str, str | int]:
    """Register and advance the active lease_generation for a run_id."""
    if x_forge_admin != "true":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid X-Forge-Admin header",
        )
    registered = _enforce_lease_fence(db, run_id, x_forge_lease_generation)
    db.commit()
    return {"run_id": str(run_id), "registered_generation": registered}


@router.post("/admin/reset", response_model=ResetResponse, tags=["admin"])
def reset_simulator_state(
    db: Session = Depends(get_db),
    run_id: UUID = Depends(_require_run_id),
    x_forge_lease_generation: int | None = Header(
        default=None, alias="X-Forge-Lease-Generation", ge=1
    ),
    x_forge_admin: str | None = Header(default=None, alias="X-Forge-Admin"),
) -> ResetResponse:
    """Experimental reset endpoint for clearing simulator state for a specific run.

    Not intended for production use; requires non-production environment,
    explicit X-Forge-Admin: true header, and X-Forge-Run-Id header.
    """
    if settings.simulator_app_env.lower() == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reset endpoint is disabled in production",
        )
    if x_forge_admin != "true":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid X-Forge-Admin header",
        )
    if x_forge_lease_generation is not None:
        _enforce_lease_fence(db, run_id, x_forge_lease_generation)

    deleted_idemp = (
        db.execute(
            delete(SimIdempotencyRecord).where(SimIdempotencyRecord.run_id == run_id)
        ).rowcount
        or 0
    )
    deleted_resources = (
        db.execute(delete(SimResource).where(SimResource.run_id == run_id)).rowcount
        or 0
    )
    db.commit()
    return ResetResponse(
        deleted_resources=deleted_resources,
        deleted_idempotency_records=deleted_idemp,
    )
