"""AdmitShield — Admissions Security Agent API.

Application factory with lifespan, CSP middleware, and routers.
Endpoints live in app/routers/{auth,portal,admin}.py.
"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings, validate_secrets
from .database import ensure_schema
from .routers import admin, auth, portal
from .scheduler import scheduler, start_scheduler

logger = logging.getLogger("admitshield")


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Startup / shutdown lifecycle."""
    validate_secrets()
    Path("data").mkdir(exist_ok=True)
    ensure_schema()
    start_scheduler()
    logger.info("AdmitShield started")
    yield
    if scheduler.running:
        scheduler.shutdown()
    logger.info("AdmitShield stopped")


app = FastAPI(
    title="AdmitShield Agent API", version="1.0.0", lifespan=lifespan,
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url="/redoc" if settings.enable_docs else None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Register routers
app.include_router(auth.router)
app.include_router(portal.router)
app.include_router(admin.router)

# Content-Security-Policy
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://challenges.cloudflare.com",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "frame-src https://challenges.cloudflare.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


MAX_BODY_BYTES = 64 * 1024  # a real application form is a few KB; anything bigger is abuse


@app.middleware("http")
async def security_headers(request: Request, call_next):
    # Reject oversized bodies BEFORE they are read and parsed (stops memory/CPU abuse).
    # Content-Length is checked up front; the schema's payload limit still covers chunked uploads.
    if request.method in ("POST", "PUT", "PATCH"):
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"detail": f"Request body too large (limit {MAX_BODY_BYTES} bytes)."})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path not in DOCS_PATHS:
        response.headers["Content-Security-Policy"] = CSP
    if request.url.path.startswith(("/v1/", "/auth/")):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/") or request.url.path in ("/", "/admin"):
        # Browser must revalidate on every load, so a deploy is never masked by a cached old build.
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/health")
def health():
    return {"status": "ok"}
