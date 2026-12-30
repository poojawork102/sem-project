"""Isolation Forest anomaly agent. It supplements - never hides - the SRS rule score."""
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sqlalchemy import func
from sqlalchemy.orm import Session

from .features import ISOLATION_FOREST_FEATURE_NAMES, isolation_forest_features, payload_fields
from .models import Application

MODEL_PATH = Path("data/isolation_forest.joblib")
MIN_TRAINING_SAMPLES = 20
FEATURE_NAMES = tuple(ISOLATION_FOREST_FEATURE_NAMES)
N_FEATURES = len(FEATURE_NAMES)  # 7: 4 traffic features + 3 data-shuffling features

# Cache the loaded model in memory to avoid joblib.load per prediction call.
_model_cache: dict | None = None
_model_mtime: float = 0.0


def _load_model() -> dict | None:
    """Load the model from disk, using cache if file hasn't changed."""
    global _model_cache, _model_mtime
    if not MODEL_PATH.exists():
        _model_cache = None
        return None
    mtime = MODEL_PATH.stat().st_mtime
    if _model_cache is None or mtime != _model_mtime:
        _model_cache = joblib.load(MODEL_PATH)
        _model_mtime = mtime
    # A model trained before the shuffling features existed has the wrong input width.
    # Treat it as "not trained" so the admin retrains instead of the app crashing.
    if _model_cache.get("n_features") != N_FEATURES:
        return None
    return _model_cache


def features_for(
    db: Session, full_name: str, email: str, ip_address: str, payload_size: int,
    at: datetime | None = None, phone: str = "", date_of_birth: str = "", statement: str = "",
) -> list[float]:
    """7-feature vector for the Isolation Forest model. Delegates to the shared features module."""
    return isolation_forest_features(db, full_name, email, ip_address, payload_size, at, phone, date_of_birth, statement)


def train(db: Session) -> dict:
    # Only applications finally allowed by an admin/agent become the normal baseline.
    samples = db.query(Application).filter(Application.status == "allow").order_by(Application.submitted_at).all()
    if len(samples) < MIN_TRAINING_SAMPLES:
        return {"trained": False, "samples": len(samples), "minimum_samples": MIN_TRAINING_SAMPLES, "message": "Generate or collect more approved normal applications before training."}
    matrix = []
    for item in samples:
        phone, dob, statement = payload_fields(item.payload)
        matrix.append(features_for(db, item.full_name, item.email, item.ip_address, len(item.payload.encode("utf-8")), item.submitted_at, phone or item.phone, dob, statement))
    model = Pipeline([("scale", StandardScaler()), ("isolation_forest", IsolationForest(contamination=0.05, random_state=42))])
    model.fit(matrix)
    raw_scores = model.decision_function(matrix)
    MODEL_PATH.parent.mkdir(exist_ok=True)
    joblib.dump({"model": model, "min_raw": float(np.min(raw_scores)), "max_raw": float(np.max(raw_scores)), "samples": len(samples), "n_features": N_FEATURES}, MODEL_PATH)
    return {"trained": True, "samples": len(samples), "message": "Isolation Forest trained from approved normal submissions."}


def assess(
    db: Session, full_name: str, email: str, ip_address: str, payload_size: int,
    at: datetime | None = None, phone: str = "", date_of_birth: str = "", statement: str = "",
) -> tuple[float | None, str]:
    artifact = _load_model()
    if artifact is None:
        return None, "not_trained"
    vector = features_for(db, full_name, email, ip_address, payload_size, at, phone, date_of_birth, statement)
    raw = float(artifact["model"].decision_function([vector])[0])
    spread = max(artifact["max_raw"] - artifact["min_raw"], 0.001)
    # Lower Isolation Forest decision values are more unusual; 0=normal, 100=very anomalous.
    score = round(max(0.0, min(100.0, (artifact["max_raw"] - raw) / spread * 100)), 2)
    return score, "anomaly" if raw < 0 else "normal"


def status(db: Session | None = None) -> dict:
    if _load_model() is None:
        # Report how many eligible (approved) samples exist so the dashboard
        # can show "8 / 20" instead of "0 / 20".
        eligible = 0
        if db is not None:
            eligible = db.query(func.count(Application.id)).filter(Application.status == "allow").scalar() or 0
        return {"trained": False, "minimum_samples": MIN_TRAINING_SAMPLES, "samples": eligible}
    artifact = _load_model()
    return {"trained": True, "samples": artifact["samples"], "features": FEATURE_NAMES}
