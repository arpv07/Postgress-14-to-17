from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.router import api_router
from app.core.config import get_settings
from app.core.database import create_schema_for_development


def create_app(
    initialize_database: bool = True,
) -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if initialize_database:
            create_schema_for_development()
        yield

    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description=(
            "AI-assisted PostgreSQL migration platform "
            "from PostgreSQL 14 to PostgreSQL 17."
        ),
        lifespan=lifespan,
    )

    raw_origins = getattr(settings, "cors_origins", "http://localhost:3000,http://127.0.0.1:3000")
    origins = [
        origin.strip()
        for origin in str(raw_origins).split(",")
        if origin.strip()
    ]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(health_router)
    application.include_router(
        api_router,
        prefix=settings.api_v1_prefix,
    )

    return application


app = create_app()