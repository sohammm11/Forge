from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.approvals import router as approvals_router
from app.api.experiments import router as experiments_router
from app.api.health import router as health_router
from app.api.runs import reconciliations_router, router as runs_router
from app.core.config import settings


def create_app() -> FastAPI:
    """Create and configure the FORGE FastAPI application."""
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="FORGE backend API for testing AI agent external side-effect correctness.",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    application.include_router(health_router)
    application.include_router(experiments_router)
    application.include_router(runs_router)
    application.include_router(reconciliations_router)
    application.include_router(approvals_router)
    return application


app = create_app()
