"""Shared feature-extraction helpers used by both Isolation Forest and XGBoost.

Centralises DB queries for IP frequency, email deduplication, traffic volume,
name similarity, and temporal signals so each model's feature builder calls
one module instead of issuing its own queries.
"""
import json
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import func
from sqlalchemy.orm import Session

from .detector import similarity
from .models import Application

# ── Primitive feature queries (each returns a scalar) ──────────────────────

def ip_count_1m(db: Session, ip: str, at: datetime, exclude_id: int | None = None) -> int:
    """Count of submissions from this IP in the last 1 minute."""
    q = db.query(func.count(Application.id)).filter(
        Application.ip_address == ip,
        Application.submitted_at >= at - timedelta(minutes=1),
        Application.submitted_at < at,
    )
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return q.scalar() or 0


def ip_count_1h(db: Session, ip: str, at: datetime, exclude_id: int | None = None) -> int:
    """Count of submissions from this IP in the last 1 hour."""
    q = db.query(func.count(Application.id)).filter(
        Application.ip_address == ip,
        Application.submitted_at >= at - timedelta(hours=1),
        Application.submitted_at < at,
    )
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return q.scalar() or 0


def traffic_count_5m(db: Session, at: datetime, exclude_id: int | None = None) -> int:
    """Total submissions across all IPs in the last 5 minutes."""
    q = db.query(func.count(Application.id)).filter(
        Application.submitted_at >= at - timedelta(minutes=5),
        Application.submitted_at < at,
    )
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return q.scalar() or 0


def email_seen(db: Session, email: str, at: datetime, exclude_id: int | None = None) -> float:
    """1.0 if this email was submitted before `at`, 0.0 otherwise."""
    q = db.query(Application.id).filter(Application.email == email, Application.submitted_at < at)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return 1.0 if q.first() else 0.0


def name_similarity_max(db: Session, full_name: str, exclude_id: int | None = None, limit: int = 200) -> float:
    """Max Ratcliff/Obershelp similarity of `full_name` against recent submissions."""
    q = db.query(Application.full_name)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    recent = q.order_by(Application.submitted_at.desc()).limit(limit).all()
    return max((similarity(full_name, r[0]) for r in recent), default=0.0)


def program_frequency(db: Session, program: str, exclude_id: int | None = None) -> float:
    """Fraction of all applications that selected this program."""
    total = db.query(func.count(Application.id)).scalar() or 1
    q = db.query(func.count(Application.id)).filter(Application.program == program)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return (q.scalar() or 0) / total


# ── Data-shuffling features ───────────────────────────────────────────────
# A data-shuffling attacker changes name/email but re-uses the same phone, date
# of birth or personal statement. Each helper only looks at rows submitted
# BEFORE `at`, so when we rebuild features for an old row during training the
# row never "matches itself".

def _clean_phone(phone: str) -> str:
    return phone.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")


def phone_reuse(db: Session, phone: str, at: datetime, exclude_id: int | None = None) -> float:
    """1.0 if the same phone number was already used by an earlier application."""
    cleaned = _clean_phone(phone or "")
    if len(cleaned) < 7:
        return 0.0
    q = db.query(Application.id).filter(
        func.replace(func.replace(func.replace(Application.phone, " ", ""), "-", ""), "(", "") == cleaned,
        Application.submitted_at < at,
    )
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return 1.0 if q.first() else 0.0


def dob_reuse(db: Session, date_of_birth: str, at: datetime, exclude_id: int | None = None) -> float:
    """1.0 if the same date of birth was already used by an earlier application."""
    if not date_of_birth:
        return 0.0
    q = db.query(Application.id).filter(
        Application.payload.contains(f'"date_of_birth": "{date_of_birth}"'),
        Application.submitted_at < at,
    )
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return 1.0 if q.first() else 0.0


def statement_similarity_max(
    db: Session, statement: str, at: datetime, exclude_id: int | None = None, limit: int = 100,
) -> float:
    """Highest text similarity (0..1) between this statement and recent earlier ones."""
    if not statement or len(statement) < 20:
        return 0.0
    q = db.query(Application.payload).filter(Application.submitted_at < at)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    best = 0.0
    for (payload_str,) in q.order_by(Application.submitted_at.desc()).limit(limit).all():
        try:
            other = json.loads(payload_str).get("statement", "")
        except (ValueError, AttributeError, TypeError):
            continue
        if not other:
            continue
        matcher = SequenceMatcher(None, statement.lower().strip(), other.lower().strip())
        # quick_ratio() is a cheap upper bound: skip the slow exact ratio when it cannot beat `best`.
        if matcher.quick_ratio() > best:
            best = max(best, matcher.ratio())
    return best


def shuffling_features(
    db: Session, phone: str, date_of_birth: str, statement: str, at: datetime, exclude_id: int | None = None,
) -> list[float]:
    """[phone_reuse, dob_reuse, statement_similarity] - the three data-shuffling signals."""
    return [
        phone_reuse(db, phone, at, exclude_id),
        dob_reuse(db, date_of_birth, at, exclude_id),
        statement_similarity_max(db, statement, at, exclude_id),
    ]


def payload_fields(payload: str | dict | None) -> tuple[str, str, str]:
    """Pull (phone, date_of_birth, statement) out of a stored/JSON payload safely."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            payload = {}
    payload = payload if isinstance(payload, dict) else {}
    return (
        str(payload.get("phone", "")),
        str(payload.get("date_of_birth", "")),
        str(payload.get("statement", "")),
    )


# ── Composite feature vectors ─────────────────────────────────────────────

def isolation_forest_features(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    at: datetime | None = None,
    phone: str = "",
    date_of_birth: str = "",
    statement: str = "",
) -> list[float]:
    """7-dimensional feature vector for the Isolation Forest model (4 traffic + 3 shuffling)."""
    at = at or datetime.now(timezone.utc)
    return [
        float(ip_count_1m(db, ip_address, at)),
        email_seen(db, email, at),
        float(traffic_count_5m(db, at)),
        float(payload_size),
        *shuffling_features(db, phone, date_of_birth, statement, at),
    ]


def xgboost_features(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    program: str,
    at: datetime | None = None,
    exclude_id: int | None = None,
    phone: str = "",
    date_of_birth: str = "",
    statement: str = "",
) -> list[float]:
    """11-dimensional feature vector for the XGBoost model (8 traffic/identity + 3 shuffling)."""
    at = at or datetime.now(timezone.utc)
    return [
        float(ip_count_1m(db, ip_address, at, exclude_id)),
        email_seen(db, email, at, exclude_id),
        float(traffic_count_5m(db, at, exclude_id)),
        float(payload_size),
        name_similarity_max(db, full_name, exclude_id),
        float(ip_count_1h(db, ip_address, at, exclude_id)),
        program_frequency(db, program, exclude_id),
        float(at.hour),
        *shuffling_features(db, phone, date_of_birth, statement, at, exclude_id),
    ]


SHUFFLING_FEATURE_NAMES = ["phone_reuse", "dob_reuse", "statement_similarity"]
ISOLATION_FOREST_FEATURE_NAMES = [
    "ip_1m", "email_seen", "traffic_5m", "payload_size", *SHUFFLING_FEATURE_NAMES,
]
XGBOOST_FEATURE_NAMES = [
    "ip_1m", "email_seen", "traffic_5m", "payload_size",
    "name_sim_max", "ip_1h", "program_freq", "hour", *SHUFFLING_FEATURE_NAMES,
]
