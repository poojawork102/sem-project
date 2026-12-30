"""XGBoost supervised classifier for admission fraud detection.

Complements the unsupervised Isolation Forest by learning from labeled data
(allow / captcha / block) to predict the appropriate action for new submissions.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import joblib
import numpy as np
from sqlalchemy import func
from sqlalchemy.orm import Session
from xgboost import XGBClassifier

from .detector import similarity
from .models import Application

MODEL_PATH = Path("data/xgboost_model.joblib")
MIN_TRAINING_SAMPLES = 30
LABEL_MAP = {"allow": 0, "captcha": 1, "block": 2}
LABEL_NAMES = {v: k for k, v in LABEL_MAP.items()}

# Cache the loaded model in memory to avoid joblib.load per prediction/status call.
_xgb_cache: dict | None = None
_xgb_mtime: float = 0.0


def _load_model() -> dict | None:
    """Load the XGBoost model from disk, using cache if file hasn't changed."""
    global _xgb_cache, _xgb_mtime
    if not MODEL_PATH.exists():
        _xgb_cache = None
        return None
    mtime = MODEL_PATH.stat().st_mtime
    if _xgb_cache is None or mtime != _xgb_mtime:
        _xgb_cache = joblib.load(MODEL_PATH)
        _xgb_mtime = mtime
    return _xgb_cache
FEATURE_NAMES = (
    "ip_submissions_last_minute",
    "same_email_seen",
    "submissions_last_five_minutes",
    "payload_size_bytes",
    "name_similarity_max",
    "ip_submissions_last_hour",
    "program_frequency",
    "hour_of_day",
)


def _features_for(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    program: str,
    at: datetime | None = None,
    exclude_id: int | None = None,
) -> list[float]:
    """Extract an 8-dimensional feature vector for a single submission.

    During training, pass ``exclude_id`` (the application's own primary key)
    so that the row being scored is not counted in its own features.  Without
    this, name_similarity_max is always 1.0 (the name compared with itself).
    """
    at = at or datetime.now(timezone.utc)
    one_min = at - timedelta(minutes=1)
    five_min = at - timedelta(minutes=5)
    one_hour = at - timedelta(hours=1)

    ip_q = db.query(func.count(Application.id)).filter(
        Application.ip_address == ip_address, Application.submitted_at >= one_min, Application.submitted_at < at
    )
    ip_h_q = db.query(func.count(Application.id)).filter(
        Application.ip_address == ip_address, Application.submitted_at >= one_hour, Application.submitted_at < at
    )
    traffic_q = db.query(func.count(Application.id)).filter(Application.submitted_at >= five_min, Application.submitted_at < at)
    email_q = db.query(Application.id).filter(Application.email == email, Application.submitted_at < at)
    names_q = db.query(Application.full_name).order_by(Application.submitted_at.desc()).limit(200)

    # During training, exclude the row itself so features reflect what the
    # model would see at prediction time (the row hasn't been inserted yet).
    if exclude_id is not None:
        ip_q = ip_q.filter(Application.id != exclude_id)
        ip_h_q = ip_h_q.filter(Application.id != exclude_id)
        traffic_q = traffic_q.filter(Application.id != exclude_id)
        email_q = email_q.filter(Application.id != exclude_id)
        names_q = names_q.filter(Application.id != exclude_id)

    ip_1m = ip_q.scalar() or 0
    ip_1h = ip_h_q.scalar() or 0
    traffic_5m = traffic_q.scalar() or 0
    email_seen = 1.0 if email_q.first() else 0.0

    # Name similarity against recent applications (sample up to 200 for speed)
    recent = names_q.all()
    name_sim_max = max((similarity(full_name, r[0]) for r in recent), default=0.0)

    # Program popularity (normalized count in whole DB)
    total_apps = db.query(func.count(Application.id)).scalar() or 1
    prog_count = db.query(func.count(Application.id)).filter(Application.program == program).scalar() or 0
    prog_freq = prog_count / total_apps

    hour = float(at.hour)

    return [
        float(ip_1m),
        email_seen,
        float(traffic_5m),
        float(payload_size),
        name_sim_max,
        float(ip_1h),
        prog_freq,
        hour,
    ]


def train(db: Session) -> dict:
    """Train an XGBoost classifier on all labeled applications."""
    samples = db.query(Application).filter(Application.status.in_(["allow", "captcha", "block"])).order_by(Application.submitted_at).all()

    if len(samples) < MIN_TRAINING_SAMPLES:
        return {
            "trained": False,
            "samples": len(samples),
            "minimum_samples": MIN_TRAINING_SAMPLES,
            "message": f"Need at least {MIN_TRAINING_SAMPLES} labeled applications. Currently have {len(samples)}.",
        }

    X = []
    y = []
    for app in samples:
        features = _features_for(
            db,
            app.full_name,
            app.email,
            app.ip_address,
            len(app.payload.encode("utf-8")) if app.payload else 0,
            app.program or "",
            app.submitted_at,
            exclude_id=app.id,
        )
        X.append(features)
        y.append(LABEL_MAP.get(app.status, 0))

    X = np.array(X)
    y = np.array(y)

    # Check we have at least 2 classes
    unique_classes = np.unique(y)
    if len(unique_classes) < 2:
        return {
            "trained": False,
            "samples": len(samples),
            "message": "Need at least 2 different status classes to train. Add some suspicious/blocked data.",
        }

    # Held-out evaluation: use 20% test split when enough samples exist,
    # otherwise report training accuracy with an honest label.
    from sklearn.model_selection import train_test_split

    test_accuracy = None
    if len(samples) >= 50:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.2, random_state=42, stratify=y
        )
    else:
        # Too few samples for a meaningful split — train on all data.
        X_train, y_train = X, y
        X_test, y_test = None, None

    model = XGBClassifier(
        n_estimators=100,
        max_depth=5,
        learning_rate=0.1,
        objective="multi:softprob",
        num_class=3,
        eval_metric="mlogloss",
        random_state=42,
        verbosity=0,
    )
    model.fit(X_train, y_train)

    train_preds = model.predict(X_train)
    train_accuracy = float(np.mean(train_preds == y_train))

    if X_test is not None:
        test_preds = model.predict(X_test)
        test_accuracy = float(np.mean(test_preds == y_test))

    # Retrain on ALL data for the production model after evaluation
    if X_test is not None:
        model.fit(X, y)

    MODEL_PATH.parent.mkdir(exist_ok=True)
    result_meta = {
        "model": model,
        "samples": len(samples),
        "train_accuracy": train_accuracy,
        "class_distribution": {LABEL_NAMES[c]: int(np.sum(y == c)) for c in unique_classes},
        "feature_names": FEATURE_NAMES,
    }
    if test_accuracy is not None:
        result_meta["test_accuracy"] = test_accuracy
    # Keep "accuracy" key pointing to the most honest number available
    result_meta["accuracy"] = test_accuracy if test_accuracy is not None else train_accuracy
    joblib.dump(result_meta, MODEL_PATH)

    acc_label = (
        f"{test_accuracy * 100:.1f}% held-out accuracy"
        if test_accuracy is not None
        else f"{train_accuracy * 100:.1f}% training accuracy (too few samples for a test split)"
    )
    return {
        "trained": True,
        "samples": len(samples),
        "accuracy": round((test_accuracy or train_accuracy) * 100, 1),
        "train_accuracy": round(train_accuracy * 100, 1),
        "test_accuracy": round(test_accuracy * 100, 1) if test_accuracy is not None else None,
        "class_distribution": {LABEL_NAMES[c]: int(np.sum(y == c)) for c in unique_classes},
        "message": f"XGBoost trained on {len(samples)} samples — {acc_label}.",
    }


def predict(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    program: str,
    at: datetime | None = None,
) -> tuple[str | None, float | None]:
    """Predict the action class and confidence for a new submission.

    Returns (predicted_action, confidence) or (None, None) if not trained.
    """
    artifact = _load_model()
    if artifact is None:
        return None, None

    model = artifact["model"]
    features = np.array([_features_for(db, full_name, email, ip_address, payload_size, program, at)])
    proba = model.predict_proba(features)[0]
    pred_class = int(np.argmax(proba))
    confidence = float(proba[pred_class])

    return LABEL_NAMES.get(pred_class, "allow"), round(confidence * 100, 1)


def status() -> dict:
    """Return the current model status for the admin dashboard."""
    artifact = _load_model()
    if artifact is None:
        return {"trained": False, "minimum_samples": MIN_TRAINING_SAMPLES}
    return {
        "trained": True,
        "samples": artifact["samples"],
        "accuracy": artifact.get("accuracy", 0),
        "class_distribution": artifact.get("class_distribution", {}),
        "features": artifact.get("feature_names", FEATURE_NAMES),
    }
