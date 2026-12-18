import hmac
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from app.api.v1.router import api_router
from app.chains.registry import close_adapters
from app.core.config import get_settings
from app.core.errors import AppError, install_error_handlers
from app.db.session import dispose_engine, get_sessionmaker
from app.services import status_service

access_log = logging.getLogger("access")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await close_adapters()
    await dispose_engine()


def create_app() -> FastAPI:
    s = get_settings()
    logging.basicConfig(level=logging.INFO)
    app = FastAPI(
        title=s.app_name,
        version="0.1.0",
        description=(
            "Non-custodial multi-chain USDT backend. Balances and transaction statuses come from "
            "the blockchain; the backend never holds private keys or signs for users."
        ),
        lifespan=lifespan,
        docs_url=None if s.environment == "production" else "/docs",
        redoc_url=None if s.environment == "production" else "/redoc",
    )
    install_error_handlers(app)
    if s.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=s.cors_origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Correlate logs with client reports. A well-formed incoming id is kept, else a new one.
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        # Path only: no query string, headers or bodies (tokens and signatures never reach logs).
        access_log.info(
            "%s %s %s %.0fms rid=%s",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
            request_id,
        )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if s.environment in ("staging", "production"):
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response

    @app.get("/health/live", tags=["health"])
    async def live():
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    async def ready():
        try:
            async with get_sessionmaker()() as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            raise AppError("not_ready", "Database unavailable", 503) from None
        return {"status": "ok", "database": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request):
        """Prometheus metrics. Off unless METRICS_TOKEN is set; then needs that bearer token."""
        token = s.metrics_token.get_secret_value() if s.metrics_token else None
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not token:
            raise AppError("not_found", "Not found", 404)
        if not hmac.compare_digest(given.encode(), token.encode()):
            raise AppError("unauthorized", "Metrics token required", 401)
        async with get_sessionmaker()() as db:
            body = await status_service.prometheus(db)
        return PlainTextResponse(body, media_type="text/plain; version=0.0.4")

    app.include_router(api_router)
    return app


app = create_app()
