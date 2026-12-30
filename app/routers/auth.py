"""Authentication endpoints."""
import logging
import secrets

from fastapi import APIRouter, HTTPException, Request

from ..config import settings
from ..ratelimit import RateLimiter
from ..schemas import LoginIn
from ..security import create_access_token

logger = logging.getLogger("admitshield.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

# Failed logins only: 5 wrong attempts per client IP in 5 minutes -> HTTP 429.
login_limiter = RateLimiter(max_events=5, window_seconds=300)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/login")
def login(data: LoginIn, request: Request):
    ip = client_ip(request)
    if login_limiter.is_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in a few minutes.")
    user_ok = secrets.compare_digest(data.username.encode(), settings.admin_username.encode())
    pass_ok = secrets.compare_digest(data.password.encode(), settings.admin_password.encode())
    if not (user_ok and pass_ok):
        login_limiter.record(ip)
        logger.warning("login_failed ip=%s", ip)
        raise HTTPException(status_code=401, detail="Incorrect admin credentials")
    login_limiter.reset(ip)
    logger.info("login_success user=%s ip=%s", data.username, ip)
    return {"access_token": create_access_token(data.username), "token_type": "bearer"}
