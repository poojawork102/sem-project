"""Explainable detection engine — the AI Security Agent's rules layer.

Each submission passes through an agentic pipeline:
  1. Rule-based signals (IP rate, duplicate identity, velocity, data-shuffling)
  2. Isolation Forest anomaly detection (unsupervised)
  3. XGBoost classification (supervised)
  4. Final decision with full explanation chain
"""
import json as _json
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import func
from sqlalchemy.orm import Session

from .config import settings
from .models import Action, Application

HARD_RULE_SCORE = 100.0
NAME_COMPARE_ROWS = 1000
NAME_SIMILARITY_THRESHOLD = 0.90
STATEMENT_SIMILARITY_THRESHOLD = 0.95  # near-copy; genuine students often write alike, so 85% was too eager


def similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, left.lower().strip(), right.lower().strip()).ratio()


def analyse_submission(
    db: Session, full_name: str, email: str, ip_address: str,
    phone: str = "", date_of_birth: str = "", statement: str = "",
    at: datetime | None = None,
) -> tuple[float, list[str]]:
    now = at or datetime.now(timezone.utc)
    minute_ago = now - timedelta(seconds=settings.rapid_submission_window_seconds)
    five_minutes_ago = now - timedelta(seconds=settings.flood_window_seconds)

    ip_count = db.scalar(db.query(func.count(Application.id)).filter(Application.ip_address == ip_address, Application.submitted_at >= minute_ago).statement) or 0
    all_recent = db.scalar(db.query(func.count(Application.id)).filter(Application.submitted_at >= five_minutes_ago).statement) or 0
    # Exact email match is queried directly (lowercased), so it is found no matter how
    # old the row is. Name similarity is only compared against the most recent rows.
    exact_email = db.query(Application.id).filter(func.lower(Application.email) == email.lower()).first() is not None
    recent_names = db.query(Application.full_name).order_by(Application.submitted_at.desc()).limit(NAME_COMPARE_ROWS).all()
    best_name_similarity = max((similarity(full_name, row[0]) for row in recent_names), default=0.0)

    # --- Data-shuffling detection: phone, DOB and statement ---
    # Attackers change name and email but reuse the same phone, DOB or personal
    # statement.  Each reuse is an independent data-shuffling signal.
    shuffling_signals: list[str] = []
    clean_phone = phone.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if clean_phone and len(clean_phone) >= 7:
        phone_match = db.query(Application.id).filter(
            func.replace(func.replace(func.replace(
                Application.phone, " ", ""), "-", ""), "(", "") == clean_phone
        ).first()
        if phone_match:
            shuffling_signals.append("Phone number matches an existing application")
    if date_of_birth:
        dob_match = db.query(Application.id).filter(
            Application.payload.contains(f'"date_of_birth": "{date_of_birth}"')
        ).first()
        if dob_match:
            shuffling_signals.append("Date of birth matches an existing application")
    if statement and len(statement) >= 20:
        recent_payloads = db.query(Application.payload).order_by(
            Application.submitted_at.desc()
        ).limit(NAME_COMPARE_ROWS).all()
        for (payload_str,) in recent_payloads:
            try:
                existing_stmt = _json.loads(payload_str).get("statement", "")
            except (ValueError, AttributeError):
                continue
            if existing_stmt and similarity(statement, existing_stmt) >= STATEMENT_SIMILARITY_THRESHOLD:
                shuffling_signals.append(
                    f"Personal statement is {similarity(statement, existing_stmt):.0%} similar to an existing application"
                )
                break

    # A look-alike name on its own is not enough (Priya Patil / Priya Patel are two people).
    # It only counts as a duplicate when a second signal agrees: the same IP already
    # submitted in the last minute, or the system is under flood.
    flooding = all_recent + 1 > settings.flood_batch_limit
    similar_name = best_name_similarity >= NAME_SIMILARITY_THRESHOLD
    similar_name_counts = similar_name and (ip_count >= 1 or flooding)
    # Data-shuffling: phone or statement match is a strong signal on its own.
    # DOB match alone is NOT enough (birthday paradox: ~20% collision at 500 rows).
    # DOB only counts when paired with another shuffling signal.
    has_phone_match = any("Phone" in s for s in shuffling_signals)
    has_statement_match = any("statement" in s for s in shuffling_signals)
    has_dob_match = any("Date of birth" in s for s in shuffling_signals)
    strong_shuffling = has_phone_match or has_statement_match or (has_dob_match and len(shuffling_signals) >= 2)
    duplicate_signal = 1.0 if exact_email or similar_name_counts or strong_shuffling else 0.0
    ip_signal = min(ip_count / settings.rapid_submission_limit, 1.0)
    velocity_signal = 1.0 if all_recent + 1 > settings.flood_batch_limit else min((all_recent + 1) / settings.flood_batch_limit, 1.0)

    # REQ-4: IP 40%, duplicate name/email 30%, velocity 30%.
    score = round(min(100.0, (ip_signal * 40 + duplicate_signal * 30 + velocity_signal * 30)), 2)

    # Global velocity rule: when traffic exceeds CAPTCHA threshold (e.g. 50 submissions
    # in 5 minutes), every new submission is elevated to at least CAPTCHA-level.
    # This catches distributed floods from many unique IPs.
    velocity_captcha_threshold = max(settings.flood_batch_limit // 14, 30)  # ~50 for default 700
    high_velocity = all_recent + 1 > velocity_captcha_threshold
    if high_velocity and score < settings.captcha_threshold:
        score = float(settings.captcha_threshold)

    # Hard rule: two or more shuffling signals (e.g. same phone AND same DOB) is decisive
    if len(shuffling_signals) >= 2:
        score = HARD_RULE_SCORE
    # Also hard-rule when the IP is over its limit AND an IDENTITY duplicate exists (same email or phone).
    # A look-alike name or statement is not identity: on a shared campus network genuine students
    # would otherwise be blocked.
    identity_duplicate = exact_email or has_phone_match
    hard_rule_hit = ip_count >= settings.rapid_submission_limit and identity_duplicate
    # Re-using an email under another application always needs verification (never a silent allow).
    if exact_email and score < settings.captcha_threshold:
        score = float(settings.captcha_threshold)
    if hard_rule_hit:
        score = HARD_RULE_SCORE
    reasons: list[str] = []
    if len(shuffling_signals) >= 2:
        reasons.append("Hard rule: multiple data-shuffling signals (reused phone/DOB/statement) -> block")
    elif hard_rule_hit:
        reasons.append("Hard rule: IP over its rate limit AND duplicate identity -> block")
    if ip_count >= settings.rapid_submission_limit:
        reasons.append(f"IP submitted {ip_count} times in the last minute (limit {settings.rapid_submission_limit})")
    elif ip_signal * 40 >= 5:
        # Below the limit the IP still adds score (40% weight); say so instead of an unexplained number.
        reasons.append(f"IP already submitted {ip_count} time(s) in the last minute (limit {settings.rapid_submission_limit}) adds {ip_signal * 40:.0f} points")
    if exact_email:
        reasons.append("Email exactly matches an existing application - held for verification and review")
    elif similar_name_counts:
        reasons.append(f"Name is {best_name_similarity:.0%} similar to an existing application and the same IP/flood signal agrees")
    elif similar_name:
        reasons.append(f"Name is {best_name_similarity:.0%} similar to an existing application (not counted alone)")
    reasons.extend(shuffling_signals)
    if high_velocity:
        reasons.append(f"High velocity: {all_recent + 1} submissions in five minutes (threshold {velocity_captcha_threshold})")
    elif flooding:
        reasons.append(f"Flood threshold exceeded: {all_recent + 1} submissions in five minutes")
    elif velocity_signal * 30 >= 5:
        # Velocity is 30% of the score, so say so instead of leaving a non-zero score unexplained.
        reasons.append(f"Elevated site traffic: {all_recent + 1} submissions in five minutes adds {velocity_signal * 30:.0f} points")
    if not reasons:
        reasons.append("No duplicate, rapid-IP, or flood indicators detected")
    return score, reasons


def choose_action(score: float) -> str:
    if score >= settings.high_risk_threshold:
        return Action.BLOCK.value
    if score >= settings.captcha_threshold:
        return Action.CAPTCHA.value
    return Action.ALLOW.value
