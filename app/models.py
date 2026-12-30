import enum
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Action(str, enum.Enum):
    """The only three decisions the system can make. Stored as plain strings in the DB."""
    ALLOW = "allow"
    CAPTCHA = "captcha"
    BLOCK = "block"


class Application(Base):
    """Linked portal application. Only ALLOWED applications are final admissions records."""
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(160), index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    reference_code: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    phone: Mapped[str] = mapped_column(String(32), default="")
    program: Mapped[str] = mapped_column(String(120), default="")
    ip_address: Mapped[str] = mapped_column(String(64), index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc), index=True)
    status: Mapped[str] = mapped_column(String(24), default=Action.ALLOW.value)
    payload: Mapped[str] = mapped_column(Text, default="{}")
    confirmed_spam: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True, index=True)


class ActivityLog(Base):
    """Independent immutable-style audit log required by SRS section 6."""
    __tablename__ = "flagged_activity_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    email: Mapped[str] = mapped_column(String(255))
    ip_address: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc), index=True)
    risk_score: Mapped[float] = mapped_column(Float)
    ai_anomaly_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ai_status: Mapped[str] = mapped_column(String(32), default="not_trained")
    suggested_action: Mapped[str] = mapped_column(String(24))
    final_action: Mapped[str] = mapped_column(String(24))
    reasons: Mapped[dict] = mapped_column(JSON)
    admin_override_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    xgb_prediction: Mapped[str | None] = mapped_column(String(24), nullable=True)
    xgb_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Agent-by-agent explanation (RuleEngine -> IsolationForest -> XGBoost -> DecisionAggregator),
    # saved so admins can see WHY a decision was made long after the request finished.
    reasoning_chain: Mapped[list | None] = mapped_column(JSON, nullable=True)
