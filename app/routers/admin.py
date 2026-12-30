"""Admin dashboard endpoints — applications list, overrides, ML training, reports, chat."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, aliased

from ..chatbot import chat_with_gemini
from ..config import settings
from ..database import get_db
from ..ml_agent import status as ai_status
from ..ml_agent import train as train_ai
from ..ml_lifecycle import rescore_unscored
from ..models import ActivityLog, Application
from ..reports import daily_csv, summary, weekly_trend_png
from ..schemas import ChatMessageIn, OverrideIn
from ..security import require_admin
from ..xgboost_agent import status as xgb_status
from ..xgboost_agent import train as xgb_train

logger = logging.getLogger("admitshield.admin")

router = APIRouter(tags=["admin"])


@router.get("/admin", include_in_schema=False)
def dashboard():
    return FileResponse("app/static/index.html")


@router.get("/v1/admin/applications")
def list_applications(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    _admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
):
    LogAlias = aliased(ActivityLog)
    query = (
        db.query(Application, LogAlias)
        .outerjoin(LogAlias, LogAlias.application_id == Application.id)
        .order_by(Application.submitted_at.desc())
    )
    total = query.count()
    rows = query.offset((page - 1) * per_page).limit(per_page).all()
    result = []
    for app_item, log in rows:
        payload_data = {}
        try:
            payload_data = json.loads(app_item.payload) if app_item.payload else {}
        except (json.JSONDecodeError, TypeError):
            payload_data = {}
        result.append({
            "id": app_item.id,
            "full_name": app_item.full_name,
            "email": app_item.email,
            "reference_code": app_item.reference_code,
            "phone": app_item.phone,
            "program": app_item.program,
            "ip_address": app_item.ip_address,
            "submitted_at": app_item.submitted_at.isoformat() if app_item.submitted_at else None,
            "status": app_item.status,
            "confirmed_spam": app_item.confirmed_spam,
            "payload": payload_data,
            "activity_id": log.id if log else None,
            "risk_score": log.risk_score if log else 0.0,
            "ai_anomaly_score": log.ai_anomaly_score if log else None,
            "ai_status": log.ai_status if log else "not_trained",
            "reasons": log.reasons if log else [],
            "admin_override_by": log.admin_override_by if log else None,
            "admin_note": log.admin_note if log else None,
            "xgb_prediction": log.xgb_prediction if log else None,
            "xgb_confidence": log.xgb_confidence if log else None,
            "reasoning_chain": log.reasoning_chain if log else None,
        })
    return {"items": result, "total": total, "page": page, "per_page": per_page}


@router.put("/v1/admin/applications/{app_id}/spam")
def toggle_spam(app_id: int, confirmed: bool = True, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    app_item = db.get(Application, app_id)
    if not app_item:
        raise HTTPException(status_code=404, detail="Application not found")
    app_item.confirmed_spam = confirmed
    db.commit()
    return {"id": app_item.id, "confirmed_spam": app_item.confirmed_spam}


@router.get("/v1/admin/activity")
def activity(limit: int = 100, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return db.query(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(min(limit, 500)).all()


@router.put("/v1/admin/activity/{activity_id}/override")
def override(activity_id: int, data: OverrideIn, admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    record = db.get(ActivityLog, activity_id)
    if not record:
        raise HTTPException(status_code=404, detail="Activity record not found")
    old_action = record.final_action
    record.final_action, record.admin_override_by, record.admin_note = data.action, admin, data.note
    application = db.get(Application, record.application_id) if record.application_id else None
    if application:
        application.status = data.action
    # Keep the history: the original agent steps stay, and the human decision is appended.
    chain = list(record.reasoning_chain or [])
    chain.append({"agent": "AdminOverride", "verdict": data.action, "detail": f"{admin} changed the decision from {old_action.upper()} to {data.action.upper()}. Note: {data.note}"})
    record.reasoning_chain = chain
    db.commit()
    logger.info("override activity_id=%d old=%s new=%s by=%s", activity_id, old_action, data.action, admin)
    return {"id": record.id, "final_action": record.final_action, "overridden_by": admin}


@router.get("/v1/admin/reports/summary")
def report_summary(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return summary(db)


@router.get("/v1/admin/ai/status")
def agent_status(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return ai_status(db)


@router.post("/v1/admin/ai/train")
def train_agent(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    result = train_ai(db)
    if result.get("trained"):
        result["rescored"] = rescore_unscored(db)
    return result


@router.get("/v1/admin/ai/xgboost/status")
def xgboost_status(_admin: str = Depends(require_admin)):
    return xgb_status()


@router.post("/v1/admin/ai/xgboost/train")
def train_xgboost(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    result = xgb_train(db)
    if result.get("trained"):
        result["rescored"] = rescore_unscored(db)
    return result


@router.get("/v1/admin/chatbot-status")
def chatbot_status(_admin: str = Depends(require_admin)):
    return {"available": bool(settings.gemini_api_key)}


@router.post("/v1/admin/chat")
def admin_chat(data: ChatMessageIn, _admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return chat_with_gemini(data.message, data.history, db)


@router.post("/v1/admin/reports/daily.csv")
def export_daily_report(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return FileResponse(daily_csv(db), media_type="text/csv", filename="daily-attack-summary.csv")


@router.post("/v1/admin/reports/weekly-trend.png")
def export_weekly_trend(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    return FileResponse(weekly_trend_png(db), media_type="image/png", filename="weekly-attack-trend.png")


@router.post("/v1/admin/cleanup")
def cleanup_confirmed_spam(_admin: str = Depends(require_admin), db: Session = Depends(get_db)):
    candidates = db.query(Application).filter(Application.confirmed_spam.is_(True)).all()
    count = len(candidates)
    for item in candidates:
        db.delete(item)
    db.commit()
    logger.info("cleanup deleted=%d confirmed_spam applications", count)
    return {"deleted_confirmed_spam_records": count, "message": "Audit entries were retained."}
