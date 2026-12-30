"""Cloudflare Turnstile CAPTCHA verification.

When the security agent scores a submission in the captcha range (40-80), the portal
shows the Turnstile widget. The applicant solves the challenge, then the backend
verifies the token with Cloudflare's siteverify API before confirming the application.

Turnstile keys are configured via environment variables:
  TURNSTILE_SITE_KEY   — public key embedded in the portal page
  TURNSTILE_SECRET_KEY — private key used server-side to verify tokens
"""
import httpx

from .config import settings

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def verify_turnstile_token(token: str, remote_ip: str | None = None) -> tuple[bool, str]:
    """Call Cloudflare's siteverify API to check a Turnstile response token.

    Returns (success: bool, error_detail: str).
    If the secret key is not configured, returns (False, "CAPTCHA not configured").
    """
    if not settings.turnstile_secret_key:
        return False, "CAPTCHA verification is not configured on the server."

    payload = {
        "secret": settings.turnstile_secret_key,
        "response": token,
    }
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        resp = httpx.post(SITEVERIFY_URL, data=payload, timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
        if data.get("success"):
            return True, ""
        codes = data.get("error-codes", [])
        return False, f"Turnstile verification failed: {', '.join(codes) or 'unknown error'}"
    except httpx.HTTPError as exc:
        return False, f"Could not reach Turnstile API: {exc}"
