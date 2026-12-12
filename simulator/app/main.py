from fastapi import FastAPI

from app.config import settings
from app.routes import router as simulator_router


def create_app() -> FastAPI:
    """Create and configure the Simulated External Service FastAPI app."""
    application = FastAPI(
        title=settings.simulator_app_name,
        version="0.1.0",
        description=(
            "Simulated external third-party API (test fixture) for FORGE "
            "controlled reliability experiments."
        ),
    )
    application.include_router(simulator_router)
    return application


app = create_app()
