import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.v1.router import api_router
from app.chains.registry import close_adapters
from app.core.config import get_settings
from app.core.errors import AppError, install_error_handlers
from app.db.session import dispose_engine, get_sessionmaker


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
            allow_headers=["Authorization", "Content-Type"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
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

    app.include_router(api_router)
    return app


app = create_app()
