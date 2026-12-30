from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, EmailStr, Field


# Cap on the JSON payload stored per submission (the portal form is well under 5 KB).
MAX_PAYLOAD_BYTES = 20_000


class SubmissionIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    ip_address: str = Field(min_length=3, max_length=64)
    payload: dict = Field(default_factory=dict)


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


class ApplicationStatusIn(BaseModel):
    reference_code: str
    email: EmailStr


class DecisionOut(BaseModel):
    activity_id: int
    risk_score: float
    ai_anomaly_score: float | None = None
    ai_status: str
    action: Literal["allow", "captcha", "block"]
    reasons: list[str]
    created_at: datetime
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
