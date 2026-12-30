"""Public-facing portal endpoints — application submission, status lookup, CAPTCHA."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import Action, ActivityLog, Application
from ..ratelimit import RateLimiter
from ..schemas import ApplicationStatusIn, CaptchaVerifyIn, HumanCheckIn, PortalApplicationIn, PortalDecisionOut, SubmissionIn
from ..security import require_submissions_api_key
from ..submission import _captcha_notice, process_submission

router = APIRouter(tags=["portal"])

# Every status lookup counts: 10 per client IP per minute.
status_limiter = RateLimiter(max_events=10, window_seconds=60)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def mask_name(full_name: str) -> str:
    """'Priya Patil' -> 'Priya P.' — reduces PII in status lookup responses."""
    parts = full_name.split()
    return " ".join([parts[0]] + [f"{p[0]}." for p in parts[1:]]) if parts else ""


@router.get("/", include_in_schema=False)
def admission_portal():
    return FileResponse("app/static/portal.html")


@router.post("/v1/submissions", response_model=None)
def assess_submission(data: SubmissionIn, _key: str = Depends(require_submissions_api_key), db: Session = Depends(get_db)):
    """Integration endpoint for a partner's existing admission portal over TLS in
    production. Requires an X-API-Key header."""
    decision, _application = process_submission(data, db)
    return decision


@router.post("/v1/portal/applications", response_model=PortalDecisionOut)
def submit_portal_application(data: PortalApplicationIn, request: Request, db: Session = Depends(get_db)):
    if data.idempotency_key:
        existing = db.query(Application).filter(Application.idempotency_key == data.idempotency_key).first()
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
    decision, application = process_submission(
        SubmissionIn(full_name=data.full_name, email=data.email, ip_address=client_ip(request), payload=payload),
        db, idempotency_key=data.idempotency_key,
    )
    return PortalDecisionOut(
        action=decision.action, created_at=decision.created_at,
        captcha_simulated=decision.captcha_simulated, notice=decision.notice,
        reference_code=application.reference_code or "",
    )


@router.get("/v1/portal/captcha-config")
def captcha_config():
    if settings.turnstile_site_key and settings.turnstile_secret_key:
        return {"enabled": True, "site_key": settings.turnstile_site_key}
    return {"enabled": False}


captcha_limiter = RateLimiter(max_events=10, window_seconds=300)


@router.post("/v1/portal/verify-captcha")
def verify_captcha(data: CaptchaVerifyIn, request: Request, db: Session = Depends(get_db)):
    from ..captcha import verify_turnstile_token

    ip = client_ip(request)
    if captcha_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many CAPTCHA verification attempts. Try again later.")
    captcha_limiter.record(ip)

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

    application.status = Action.ALLOW.value
    log = db.query(ActivityLog).filter(ActivityLog.application_id == application.id).order_by(ActivityLog.created_at.desc()).first()
    if log:
        log.final_action = Action.ALLOW.value
    db.commit()
    return {"status": "verified", "action": "allow", "reference_code": application.reference_code}


@router.post("/v1/portal/verify-human")
def verify_human(data: HumanCheckIn, request: Request):
    """Server-side check of the Turnstile challenge shown when someone opens the site from a receipt QR code."""
    from ..captcha import verify_turnstile_token

    ip = client_ip(request)
    if captcha_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many verification attempts. Try again later.")
    captcha_limiter.record(ip)
    success, error = verify_turnstile_token(data.turnstile_token, remote_ip=ip)
    if not success:
        raise HTTPException(status_code=400, detail=error)
    return {"status": "verified"}


@router.post("/v1/portal/application-status")
def portal_application_status(data: ApplicationStatusIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    if status_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many status lookups. Please wait a minute and try again.")
    status_limiter.record(ip)
    application = db.query(Application).filter(
        Application.reference_code == data.reference_code.strip().upper(),
        func.lower(Application.email) == str(data.email).lower(),
    ).first()
    if not application:
        raise HTTPException(status_code=404, detail="No application matches that reference and email.")
    labels = {
        Action.ALLOW.value: "Application received",
        Action.CAPTCHA.value: "Verification required",
        Action.BLOCK.value: "Application held for review",
    }
    return {
        "reference_code": application.reference_code,
        "program": application.program,
        "submitted_at": application.submitted_at,
        "status": labels.get(application.status, application.status),
        "raw_status": application.status,
        "full_name": mask_name(application.full_name),
    }
