import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

# Cap on the JSON payload stored per submission (the portal form is well under 5 KB).
MAX_PAYLOAD_BYTES = 20_000


def _clean_name(value: str) -> str:
    """Names are plain text: reject markup characters instead of storing them."""
    value = value.strip()
    if re.search(r"[<>{}\[\]\\;\"`]", value):
        raise ValueError("Name contains invalid characters")
    return value


class SubmissionIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    ip_address: str = Field(min_length=3, max_length=64)
    payload: dict = Field(default_factory=dict)

    _name_ok = field_validator("full_name")(_clean_name)


class PortalApplicationIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=32)
    program: str = Field(min_length=2, max_length=120)
    date_of_birth: str = Field(min_length=8, max_length=20)
    city: str = Field(min_length=2, max_length=100)
    statement: str = Field(min_length=20, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=64, description="Client-generated UUID to prevent duplicate submissions")

    _name_ok = field_validator("full_name")(_clean_name)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        # Allow digits, spaces, hyphens, parens, plus sign
        cleaned = re.sub(r"[\s\-\(\)]", "", v)
        if not re.fullmatch(r"\+?\d{7,15}", cleaned):
            raise ValueError("Phone must be 7-15 digits, optionally starting with +")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def validate_dob(cls, v: str) -> str:
        # Accept YYYY-MM-DD format
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("Date of birth must be in YYYY-MM-DD format")
        try:
            dob = datetime.strptime(v, "%Y-%m-%d").date()
        except ValueError:
            raise ValueError("Invalid date of birth")
        today = datetime.now().date()
        if dob >= today:
            raise ValueError("Date of birth must be in the past")
        age = (today - dob).days / 365.25
        if age < 15 or age > 100:
            raise ValueError("Applicant age must be between 15 and 100")
        return v


class ApplicationStatusIn(BaseModel):
    reference_code: str
    email: EmailStr


class AgentStep(BaseModel):
    """One step of the agentic security pipeline's reasoning chain."""
    agent: str  # e.g. "RuleEngine", "IsolationForest", "XGBoost", "DecisionAggregator"
    verdict: str  # e.g. "pass", "flag", "anomaly", "normal", "block"
    detail: str  # human-readable explanation


class DecisionOut(BaseModel):
    activity_id: int
    risk_score: float
    ai_anomaly_score: float | None = None
    ai_status: str
    action: Literal["allow", "captcha", "block"]
    reasons: list[str]
    created_at: datetime
    # Agentic reasoning chain: each agent in the pipeline explains its verdict.
    agent_reasoning: list[AgentStep] = Field(default_factory=list)
    xgb_prediction: str | None = None
    xgb_confidence: float | None = None
    # True when action == "captcha": the decision is recorded but no challenge is enforced.
    captcha_simulated: bool = False
    notice: str | None = None


class PortalDecisionOut(BaseModel):
    """What an applicant may see: the outcome only, never the risk score or reasons."""
    action: Literal["allow", "captcha", "block"]
    created_at: datetime
    reference_code: str
    captcha_simulated: bool = False
    notice: str | None = None


class CaptchaVerifyIn(BaseModel):
    """Sent after the applicant passes the Turnstile widget."""
    reference_code: str = Field(min_length=6, max_length=30)
    email: EmailStr
    turnstile_token: str = Field(min_length=10, max_length=4096)


class OverrideIn(BaseModel):
    action: Literal["allow", "captcha", "block"]
    note: str = Field(min_length=3, max_length=1000)


class LoginIn(BaseModel):
    username: str
    password: str


class ChatMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict] = Field(default_factory=list)
