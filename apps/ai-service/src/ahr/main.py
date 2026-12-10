"""FastAPI application entry point for the AI/ingestion worker.

Scope per AHR-ARCH-200 §3: source adapters, extraction, enrichment, clustering,
embedding, rerank and answer generation. This service must not own user
permissions, favourites or email business facts.
"""

from __future__ import annotations

from fastapi import FastAPI

from ahr import tracing
from ahr.config import get_settings
from ahr.health import router as health_router
from ahr.observability import RequestIdMiddleware, configure_logging
from ahr.rag.api import profile_router as rag_profile_router
from ahr.rag.api import router as rag_router


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.service_name)
    # No-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set and the optional exporter
    # is installed. Logging is configured first so the tracer's own startup
    # line is formatted like everything else.
    tracing.configure(settings.service_name)

    app = FastAPI(
        title="AI Hot Radar AI Service",
        version="0.1.0",
        docs_url="/docs" if settings.app_env == "local" else None,
    )
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health_router)
    app.include_router(rag_router)
    app.include_router(rag_profile_router)
    return app


app = create_app()
