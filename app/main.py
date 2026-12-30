import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy import func
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from .config import settings, validate_secrets
from .ratelimit import RateLimiter
from .database import ensure_schema, get_db
from .submission import _captcha_notice, process_submission
from .models import Action, ActivityLog, Application
from .reports import daily_csv, summary, weekly_trend_png
from .scheduler import scheduler, start_scheduler
from .ml_agent import status as ai_status, train as train_ai
from .xgboost_agent import status as xgb_status, train as xgb_train
from .chatbot import chat_with_gemini
from .schemas import ApplicationStatusIn, CaptchaVerifyIn, ChatMessageIn, DecisionOut, LoginIn, OverrideIn, PortalApplicationIn, PortalDecisionOut, SubmissionIn
from .security import create_access_token, require_admin, require_submissions_api_key

logger = logging.getLogger("admitshield")


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Startup / shutdown lifecycle — replaces deprecated @app.on_event."""
    validate_secrets()
    Path("data").mkdir(exist_ok=True)
    ensure_schema()
    start_scheduler()
    logger.info("AdmitShield started")
    yield
    if scheduler.running:
        scheduler.shutdown()
    logger.info("AdmitShield stopped")


app = FastAPI(title="AdmitShield Agent API", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Failed logins only: 5 wrong attempts per client IP in 5 minutes -> HTTP 429.
login_limiter = RateLimiter(max_events=5, window_seconds=300)
# Every status lookup counts: 10 per client IP per minute -> HTTP 429 (slows guessing of reference codes).
status_limiter = RateLimiter(max_events=10, window_seconds=60)


# Content-Security-Policy: scripts only from our own origin (no inline script, no eval), so
# an injected <script> or onerror= attribute cannot run even if an escaping bug slips in.
# 'unsafe-inline' is allowed for styles only (the admin charts set a CSS variable inline).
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
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")  # Swagger UI loads scripts from a CDN


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path not in DOCS_PATHS:
        response.headers["Content-Security-Policy"] = CSP
    if request.url.path.startswith(("/v1/", "/auth/")):
        response.headers["Cache-Control"] = "no-store"  # applicant/admin data must not sit in caches
    return response


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def mask_name(full_name: str) -> str:
    """'Priya Patil' -> 'Priya P.' so a guessed reference code does not reveal the full name."""
    parts = full_name.split()
    return " ".join([parts[0]] + [f"{p[0]}." for p in parts[1:]]) if parts else ""



@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def admission_portal():
    return FileResponse("app/static/portal.html")


@app.get("/admin", include_in_schema=False)
def dashboard():
    return FileResponse("app/static/index.html")


@app.post("/auth/login")
def login(data: LoginIn, request: Request):
    ip = client_ip(request)
    if login_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in a few minutes.")
    # compare_digest takes constant time, so response timing does not leak how much matched.
    # Both fields are always compared (no short-circuit) and encoded so non-ASCII input is safe.
    user_ok = secrets.compare_digest(data.username.encode(), settings.admin_username.encode())
    pass_ok = secrets.compare_digest(data.password.encode(), settings.admin_password.encode())
    if not (user_ok and pass_ok):
        login_limiter.record(ip)
        raise HTTPException(status_code=401, detail="Incorrect admin credentials")
    login_limiter.reset(ip)
    return {"access_token": create_access_token(data.username), "token_type": "bearer"}


@app.post("/v1/submissions", response_model=DecisionOut)
def assess_submission(data: SubmissionIn, _key: str = Depends(require_submissions_api_key), db: Session = Depends(get_db)):
    """Integration endpoint for a partner's existing admission portal over TLS in
    production. Requires an X-API-Key header because, unlike /v1/portal/applications,
    the caller (not this server) is trusted to report the real applicant IP."""
    decision, _application = process_submission(data, db)
    return decision


@app.post("/v1/portal/applications", response_model=PortalDecisionOut)
def submit_portal_application(data: PortalApplicationIn, request: Request, db: Session = Depends(get_db)):
    # Idempotency: if the client sent the same key before, return the original result.
    # This prevents duplicate submissions from double-clicks or network retries.
    if data.idempotency_key:
        existing = (
            db.query(Application)
            .filter(Application.idempotency_key == data.idempotency_key)
            .first()
        )
        if existing:
            is_captcha = existing.status == Action.CAPTCHA.value
            return PortalDecisionOut(
                action=existing.status,
                created_at=existing.submitted_at,
                captcha_simulated=is_captcha and not (settings.turnstile_site_key and settings.turnstile_secret_key),
                notice=_captcha_notice() if is_captcha else None,
                reference_code=existing.reference_code or "",
            )
    payload = data.model_dump(exclude={"full_name", "email", "idempotency_key"})
    decision, application = process_submission(SubmissionIn(full_name=data.full_name, email=data.email, ip_address=client_ip(request), payload=payload), db, idempotency_key=data.idempotency_key)
    # The applicant only learns the outcome. The score and reasons stay admin-only,
    # otherwise an attacker could read the thresholds back and tune around them.
    return PortalDecisionOut(action=decision.action, created_at=decision.created_at, captcha_simulated=decision.captcha_simulated, notice=decision.notice, reference_code=application.reference_code or "")


@app.get("/v1/portal/captcha-config")
def captcha_config():
    """Return the public Turnstile site key so the portal JS can render the widget.
    Returns enabled=false when Turnstile is not configured (dev/test)."""
    if settings.turnstile_site_key and settings.turnstile_secret_key:
        return {"enabled": True, "site_key": settings.turnstile_site_key}
    return {"enabled": False}


@app.post("/v1/portal/verify-captcha")
def verify_captcha(data: CaptchaVerifyIn, request: Request, db: Session = Depends(get_db)):
    """After the portal shows a Turnstile widget for a captcha-scored submission,
    the browser sends the Turnstile response token here. We verify it with
    Cloudflare's siteverify API and, if valid, upgrade the application to 'allow'."""
    from .captcha import verify_turnstile_token

    application = (
        db.query(Application)
        .filter(
            Application.reference_code == data.reference_code.strip().upper(),
            func.lower(Application.email) == str(data.email).lower(),
            Application.status == Action.CAPTCHA.value,
        )
        .first()
    )
    if not application:
        raise HTTPException(status_code=404, detail="No pending captcha application matches that reference and email.")

    success, error = verify_turnstile_token(data.turnstile_token, remote_ip=client_ip(request))
    if not success:
        raise HTTPException(status_code=400, detail=error)

    # Passed! Upgrade from captcha -> allow.
    application.status = Action.ALLOW.value
    # Also update the activity log's final_action so the admin dashboard reflects it.
    log = (
        db.query(ActivityLog)
        .filter(ActivityLog.application_id == application.id)
        .order_by(ActivityLog.created_at.desc())
        .first()
    )
    if log:
        log.final_action = Action.ALLOW.value
    db.commit()
    return {"status": "verified", "action": "allow", "reference_code": application.reference_code}


@app.post("/v1/portal/application-status")
def portal_application_status(data: ApplicationStatusIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    if status_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many status lookups. Please wait a minute and try again.")
    status_limiter.record(ip)
    application = db.query(Application).filter(Application.reference_code == data.reference_code.strip().upper(), func.lower(Application.email) == str(data.email).lower()).first()
    if not application:
        raise HTTPException(status_code=404, detail="No application matches that reference and email.")
    labels = {Action.ALLOW.value: "Application received", Action.CAPTCHA.value: "Verification required", Action.BLOCK.value: "Application held for review"}
    # Data minimisation: the 6-hex ref code is a weak secret, so return only what the status
    # page needs. Phone, DOB, statement and the email are never sent back; the name is masked.
    return {
        "reference_code": application.reference_code,
        "program": application.program,
        "submitted_at": application.submitted_at,
        "status": labels.get(application.status, application.status),
        "raw_status": application.status,
        "full_name": mask_name(application.full_name),
    }


@app.get("/v1/admin/applications")
def list_applications(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    # Fixed N+1: single LEFT JOIN instead of loading all apps + all logs separately.
    from sqlalchemy.orm import aliased
    LogAlias = aliased(ActivityLog)
    rows = (
        db.query(Application, LogAlias)
        .outerjoin(LogAlias, LogAlias.application_id == Application.id)
        .order_by(Application.submitted_at.desc())
        .all()
    )
    result = []
    for app_item, log in rows:
        payload_data = {}
        try:
            payload_data = json.loads(app_item.payload) if app_item.payload else {}
        except (json.JSONDecodeError, TypeError):
            payload_data = {}
        result.append({
            "id": app_item.id,
            "full_name": app_item.full_name,
            "email": app_item.email,
            "reference_code": app_item.reference_code,
            "phone": app_item.phone,
            "program": app_item.program,
            "ip_address": app_item.ip_address,
            "submitted_at": app_item.submitted_at.isoformat() if app_item.submitted_at else None,
            "status": app_item.status,
            "confirmed_spam": app_item.confirmed_spam,
            "payload": payload_data,
            "activity_id": log.id if log else None,
            "risk_score": log.risk_score if log else 0.0,
            "ai_anomaly_score": log.ai_anomaly_score if log else None,
            "ai_status": log.ai_status if log else "not_trained",
            "reasons": log.reasons if log else [],
            "admin_override_by": log.admin_override_by if log else None,
            "admin_note": log.admin_note if log else None,
            "xgb_prediction": log.xgb_prediction if log else None,
            "xgb_confidence": log.xgb_confidence if log else None,
        })
    return result


@app.put("/v1/admin/applications/{app_id}/spam")
def toggle_spam(app_id: int, confirmed: bool = True, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    app_item = db.get(Application, app_id)
    if not app_item:
        raise HTTPException(status_code=404, detail="Application not found")
    app_item.confirmed_spam = confirmed
    db.commit()
    return {"id": app_item.id, "confirmed_spam": app_item.confirmed_spam}


@app.get("/v1/admin/activity")
def activity(limit: int = 100, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return db.query(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(min(limit, 500)).all()


@app.put("/v1/admin/activity/{activity_id}/override")
def override(activity_id: int, data: OverrideIn, admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    record = db.get(ActivityLog, activity_id)
    if not record:
        raise HTTPException(status_code=404, detail="Activity record not found")
    record.final_action, record.admin_override_by, record.admin_note = data.action, admin, data.note
    application = db.get(Application, record.application_id) if record.application_id else None
    if application:
        application.status = data.action
    db.commit()
    return {"id": record.id, "final_action": record.final_action, "overridden_by": admin}


@app.get("/v1/admin/reports/summary")
def report_summary(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return summary(db)


@app.get("/v1/admin/ai/status")
def agent_status(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return ai_status(db)


@app.post("/v1/admin/ai/train")
def train_agent(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return train_ai(db)


@app.get("/v1/admin/ai/xgboost/status")
def xgboost_status(_admin: str = Depends(require_admin)):
    return xgb_status()


@app.post("/v1/admin/ai/xgboost/train")
def train_xgboost(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return xgb_train(db)


@app.get("/v1/admin/chatbot-status")
def chatbot_status(_admin: str = Depends(require_admin)):
    """Let the frontend know whether the AI chatbot is available."""
    return {"available": bool(settings.gemini_api_key)}


@app.post("/v1/admin/chat")
def admin_chat(data: ChatMessageIn, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return chat_with_gemini(data.message, data.history, db)


@app.post("/v1/admin/reports/daily.csv")
def export_daily_report(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return FileResponse(daily_csv(db), media_type="text/csv", filename="daily-attack-summary.csv")


@app.post("/v1/admin/reports/weekly-trend.png")
def export_weekly_trend(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return FileResponse(weekly_trend_png(db), media_type="image/png", filename="weekly-attack-trend.png")


@app.post("/v1/admin/cleanup")
def cleanup_confirmed_spam(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    # Safety requirement: only previously admin-confirmed spam is deleted.
    candidates = db.query(Application).filter(Application.confirmed_spam.is_(True)).all()
    count = len(candidates)
    for item in candidates:
        db.delete(item)
    db.commit()
    return {"deleted_confirmed_spam_records": count, "message": "Audit entries were retained."}
