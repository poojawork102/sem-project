"""Shared feature-extraction helpers used by both Isolation Forest and XGBoost.

Centralises DB queries for IP frequency, email deduplication, traffic volume,
name similarity, and temporal signals so each model's feature builder calls
one module instead of issuing its own queries.
"""
from datetime import datetime, timedelta, timezone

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
    q = db.query(Application.full_name).order_by(Application.submitted_at.desc()).limit(limit)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    recent = q.all()
    return max((similarity(full_name, r[0]) for r in recent), default=0.0)


def program_frequency(db: Session, program: str, exclude_id: int | None = None) -> float:
    """Fraction of all applications that selected this program."""
    total = db.query(func.count(Application.id)).scalar() or 1
    q = db.query(func.count(Application.id)).filter(Application.program == program)
    if exclude_id is not None:
        q = q.filter(Application.id != exclude_id)
    return (q.scalar() or 0) / total


# ── Composite feature vectors ─────────────────────────────────────────────

def isolation_forest_features(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    at: datetime | None = None,
) -> list[float]:
    """4-dimensional feature vector for the Isolation Forest model."""
    at = at or datetime.now(timezone.utc)
    return [
        float(ip_count_1m(db, ip_address, at)),
        email_seen(db, email, at),
        float(traffic_count_5m(db, at)),
        float(payload_size),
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
) -> list[float]:
    """8-dimensional feature vector for the XGBoost model."""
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
    ]


XGBOOST_FEATURE_NAMES = [
    "ip_1m", "email_seen", "traffic_5m", "payload_size",
    "name_sim_max", "ip_1h", "program_freq", "hour",
]
