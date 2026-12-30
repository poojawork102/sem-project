"""Keeps the ML agents usable without manual steps.

1. `ensure_models`  - trains Isolation Forest / XGBoost automatically once enough data exists,
                      so a fresh deployment does not stay "not trained" forever.
2. `rescore_unscored` - records saved before a model existed are scored after training.
   Only the ML columns and the ML steps of the reasoning chain are filled in; the rule score
   and final decision are NEVER changed (the rule engine stays authoritative).
"""
import logging
import threading

from sqlalchemy.orm import Session

from . import ml_agent, xgboost_agent
from .features import payload_fields
from .models import Action, ActivityLog, Application
from .schemas import AgentStep

logger = logging.getLogger(__name__)
_train_lock = threading.Lock()


def ml_steps(ai_score, agent_status, xgb_pred, xgb_conf, late: bool = False) -> list[AgentStep]:
    """The Isolation Forest and XGBoost steps of the reasoning chain."""
    suffix = " (scored after training; decision unchanged)" if late else ""
    if ai_score is not None:
        iso_detail = f"Anomaly score {ai_score:.1f}/100 - {'outlier detected in submission pattern' if agent_status == 'anomaly' else 'submission pattern within normal range'}{suffix}"
    else:
        iso_detail = f"Not scored - needs {ml_agent.MIN_TRAINING_SAMPLES}+ approved applications to train"
    if xgb_pred:
        xgb_detail = f"Classified as '{xgb_pred}' with {xgb_conf:.1f}% confidence{suffix}"
    else:
        xgb_detail = f"Not scored - needs {xgboost_agent.MIN_TRAINING_SAMPLES}+ labelled applications to train"
    return [
        AgentStep(agent="IsolationForest", verdict=agent_status, detail=iso_detail),
        AgentStep(agent="XGBoost", verdict=xgb_pred or "skipped", detail=xgb_detail),
    ]


def rescore_unscored(db: Session) -> int:
    """Fill in missing ML scores on older records. Returns how many records were updated."""
    iso_ready = ml_agent._load_model() is not None
    xgb_ready = xgboost_agent._load_model() is not None
    if not (iso_ready or xgb_ready):
        return 0
    logs = (
        db.query(ActivityLog)
        .filter((ActivityLog.ai_anomaly_score.is_(None)) | (ActivityLog.xgb_prediction.is_(None)))
        .all()
    )
    updated = 0
    for log in logs:
        app = db.get(Application, log.application_id) if log.application_id else None
        if app is None:
            continue
        phone, dob, statement = payload_fields(app.payload)
        phone = phone or app.phone or ""
        size = len((app.payload or "").encode("utf-8"))
        changed = False
        if iso_ready and log.ai_anomaly_score is None:
            score, status = ml_agent.assess(db, app.full_name, app.email, app.ip_address, size, app.submitted_at, phone, dob, statement)
            if score is not None:
                log.ai_anomaly_score, log.ai_status, changed = score, status, True
        if xgb_ready and log.xgb_prediction is None:
            pred, conf = xgboost_agent.predict(db, app.full_name, app.email, app.ip_address, size, app.program or "", app.submitted_at, phone, dob, statement)
            if pred:
                log.xgb_prediction, log.xgb_confidence, changed = pred, conf, True
        if not changed:
            continue
        if log.reasoning_chain:
            late = {s.agent: s for s in ml_steps(log.ai_anomaly_score, log.ai_status, log.xgb_prediction, log.xgb_confidence, late=True)}
            log.reasoning_chain = [late[s["agent"]].model_dump() if s.get("agent") in late else s for s in log.reasoning_chain]
        updated += 1
    if updated:
        db.commit()
        logger.info("ml_rescore updated=%d", updated)
    return updated


def ensure_models(db: Session) -> bool:
    """Train any missing/stale model that now has enough data. True if something was trained."""
    if ml_agent._load_model() is not None and xgboost_agent._load_model() is not None:
        return False
    if not _train_lock.acquire(blocking=False):
        return False  # another request is already training
    try:
        trained = False
        if ml_agent._load_model() is None:
            approved = db.query(Application).filter(Application.status == Action.ALLOW.value).count()
            if approved >= ml_agent.MIN_TRAINING_SAMPLES:
                trained |= bool(ml_agent.train(db).get("trained"))
        if xgboost_agent._load_model() is None:
            labelled = db.query(Application).filter(Application.status.in_(["allow", "captcha", "block"])).count()
            if labelled >= xgboost_agent.MIN_TRAINING_SAMPLES:
                trained |= bool(xgboost_agent.train(db).get("trained"))
        if trained:
            logger.info("ml_auto_trained")
            rescore_unscored(db)
        return trained
    except Exception:  # noqa: BLE001 - training problems must never block an applicant
        logger.exception("ml_auto_train_failed")
        db.rollback()
        return False
    finally:
        _train_lock.release()
