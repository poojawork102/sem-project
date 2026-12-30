"""Single submission pipeline: rules score + ML scores -> allow / captcha / block, then persist."""
import json
import logging
import secrets
import threading
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .config import settings as _cfg
from .detector import analyse_submission, choose_action
from .features import payload_fields
from .ml_agent import assess as assess_ai
from .models import Action, ActivityLog, Application
from .schemas import MAX_PAYLOAD_BYTES, AgentStep, DecisionOut, SubmissionIn
from .xgboost_agent import predict as xgb_predict

logger = logging.getLogger("admitshield.submission")

_submission_lock = threading.Lock()
def _captcha_notice() -> str:
    """Return the right notice depending on whether Turnstile is configured."""
    from .config import settings
    if settings.turnstile_site_key and settings.turnstile_secret_key:
        return "A CAPTCHA challenge is required to confirm your submission."
    return "Simulated: no CAPTCHA challenge is enforced yet; this decision is recorded for admin review only."

CAPTCHA_NOTICE = "placeholder"  # Legacy reference — callers should use _captcha_notice()


def process_submission(data: SubmissionIn, db: Session, at: datetime | None = None, idempotency_key: str | None = None) -> tuple[DecisionOut, Application]:
    """The single submission pipeline: portal, partner API, seed script and CSV import all use it.

    `at` lets the seed/import scripts replay historical timestamps; live requests leave it None.
    `idempotency_key` is stored on the Application for duplicate-submit prevention."""
    now = at or datetime.now(timezone.utc)
    payload_bytes = len(json.dumps(data.payload).encode("utf-8"))
    if payload_bytes > MAX_PAYLOAD_BYTES:
        # Unbounded extra fields would let one request bloat the DB and every ML feature query.
        raise HTTPException(status_code=413, detail=f"Submission too large (limit {MAX_PAYLOAD_BYTES} bytes).")
    program = str(data.payload.get("program", ""))
    # ML scores are supplementary and do not affect the limits, so they run outside the lock.
    phone, dob, statement = payload_fields(data.payload)
    ai_score, agent_status = assess_ai(db, data.full_name, str(data.email), data.ip_address, payload_bytes, at, phone, dob, statement)
    xgb_pred, xgb_conf = xgb_predict(db, data.full_name, str(data.email), data.ip_address, payload_bytes, program, at, phone, dob, statement)
    reference_code = f"CAP-{now:%Y%m%d}-{secrets.token_hex(3).upper()}"
    # Race fix: analyse_submission COUNTS earlier rows and we then INSERT this one. Without
    # a lock, N concurrent requests could all count "0 so far" and all pass the limit.
    # Holding the lock over count + insert + commit makes that sequence atomic per process.
    # Limitation: it does not protect multiple uvicorn workers/containers; for that,
    # use a DB-level lock (e.g. Postgres advisory lock) or a shared counter such as Redis.
    with _submission_lock:
        score, reasons = analyse_submission(
            db, data.full_name, data.email, data.ip_address,
            phone=str(data.payload.get("phone", "")),
            date_of_birth=str(data.payload.get("date_of_birth", "")),
            statement=str(data.payload.get("statement", "")),
            at=at,
        )
        action = choose_action(score)

        # ML escalation: if Isolation Forest flags an anomaly and rules say ALLOW,
        # escalate to CAPTCHA.  ML never overrides a BLOCK or downgrades severity.
        if action == Action.ALLOW.value and agent_status == "anomaly":
            action = Action.CAPTCHA.value
            reasons.append("ML escalation: Isolation Forest anomaly overrides ALLOW → CAPTCHA")

        # Agentic reasoning chain: each agent explains its verdict. Saved with the audit log.
        # The detector adds a "nothing found" sentence when no rule fires; that is not a signal.
        signals = [r for r in reasons if not r.startswith("No duplicate")]
        reasoning = [
            AgentStep(
                agent="RuleEngine",
                verdict="block" if score >= _cfg.high_risk_threshold else ("flag" if score >= _cfg.captcha_threshold else "pass"),
                detail=f"Risk score {score}/100 from {len(signals)} signal(s): {'; '.join(signals)}" if signals else f"Risk score {score}/100 - no suspicious signals detected",
            ),
            AgentStep(
                agent="IsolationForest",
                verdict=agent_status,
                detail=f"Anomaly score {ai_score:.1f}/100 — {'outlier detected in submission pattern' if agent_status == 'anomaly' else 'submission pattern within normal range'}" if ai_score is not None else "Model not trained yet — skipped",
            ),
            AgentStep(
                agent="XGBoost",
                verdict=xgb_pred or "skipped",
                detail=f"Classified as '{xgb_pred}' with {xgb_conf:.1f}% confidence" if xgb_pred else "Model not trained yet — skipped",
            ),
            AgentStep(
                agent="DecisionAggregator",
                verdict=action,
                detail=f"Final decision: {action.upper()} — rule score is authoritative; ML agents are supplementary signals",
            ),
        ]

        application = Application(full_name=data.full_name, email=str(data.email), ip_address=data.ip_address, status=action, reference_code=reference_code, phone=str(data.payload.get("phone", "")), program=program, payload=json.dumps(data.payload), submitted_at=now, idempotency_key=idempotency_key)
        db.add(application)
        db.flush()
        log = ActivityLog(application_id=application.id, full_name=data.full_name, email=str(data.email), ip_address=data.ip_address, risk_score=score, ai_anomaly_score=ai_score, ai_status=agent_status, suggested_action=action, final_action=action, reasons=reasons, xgb_prediction=xgb_pred, xgb_confidence=xgb_conf, reasoning_chain=[step.model_dump() for step in reasoning], created_at=now)
        db.add(log)
        db.commit()
    db.refresh(log)
    logger.info(
        "submission_decided ref=%s action=%s score=%s ip=%s ai=%s xgb=%s",
        reference_code, action, score, data.ip_address,
        f"{ai_score:.1f}" if ai_score is not None else "n/a",
        xgb_pred or "n/a",
    )
    # No CAPTCHA widget is wired in yet, so "captcha" is a recorded decision only.
    # Say so explicitly instead of implying the applicant was actually challenged.
    is_captcha = action == Action.CAPTCHA.value
    notice = _captcha_notice() if is_captcha else None
    # captcha_simulated is True only when Turnstile is NOT configured.
    simulated = is_captcha and not (_cfg.turnstile_site_key and _cfg.turnstile_secret_key)

    decision = DecisionOut(
        activity_id=log.id, risk_score=score, ai_anomaly_score=ai_score,
        ai_status=agent_status, action=action, reasons=reasons,
        created_at=log.created_at, agent_reasoning=reasoning,
        xgb_prediction=xgb_pred, xgb_confidence=xgb_conf,
        captcha_simulated=simulated, notice=notice,
    )
    return decision, application
