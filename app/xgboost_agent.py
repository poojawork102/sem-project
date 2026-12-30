"""XGBoost supervised classifier for admission fraud detection.

Complements the unsupervised Isolation Forest by learning from labeled data
(allow / captcha / block) to predict the appropriate action for new submissions.
"""
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
from sqlalchemy.orm import Session
from xgboost import XGBClassifier

from .features import XGBOOST_FEATURE_NAMES, payload_fields, xgboost_features
from .models import ActivityLog, Application

MODEL_PATH = Path("data/xgboost_model.joblib")
MIN_TRAINING_SAMPLES = 30
LABEL_MAP = {"allow": 0, "captcha": 1, "block": 2}
LABEL_NAMES = {v: k for k, v in LABEL_MAP.items()}
FEATURE_NAMES = XGBOOST_FEATURE_NAMES
N_FEATURES = len(FEATURE_NAMES)  # 11: 8 traffic/identity + 3 data-shuffling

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
    # A model trained before the shuffling features existed has the wrong input width: retrain needed.
    if len(_xgb_cache.get("feature_names", [])) != N_FEATURES:
        return None
    return _xgb_cache


def _features_for(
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
    """11-dimensional feature vector. Delegates to shared features module."""
    return xgboost_features(db, full_name, email, ip_address, payload_size, program, at, exclude_id, phone, date_of_birth, statement)


def train(db: Session) -> dict:
    """Train an XGBoost classifier on all labeled applications.

    Labels come from admin overrides when available (ground truth from human
    review), falling back to the rule-engine status otherwise.
    """
    samples = db.query(Application).filter(Application.status.in_(["allow", "captcha", "block"])).order_by(Application.submitted_at).all()

    if len(samples) < MIN_TRAINING_SAMPLES:
        return {
            "trained": False,
            "samples": len(samples),
            "minimum_samples": MIN_TRAINING_SAMPLES,
            "message": f"Need at least {MIN_TRAINING_SAMPLES} labeled applications. Currently have {len(samples)}.",
        }

    # Build a map of admin overrides: application_id -> overridden final_action.
    # Admin overrides are the authoritative label (human review), so they take
    # precedence over the automated rule-engine status.
    # WARNING: Without overrides the labels are the rule engine's own output,
    # making training circular — the model learns to replicate rules, not to
    # generalise.  The override count is reported so the admin can see this.
    override_map: dict[int, str] = {}
    overrides = db.query(ActivityLog.application_id, ActivityLog.final_action).filter(
        ActivityLog.admin_override_by.isnot(None),
        ActivityLog.application_id.isnot(None),
    ).all()
    for app_id, action in overrides:
        override_map[app_id] = action

    X = []
    y = []
    for app in samples:
        phone, dob, statement = payload_fields(app.payload)
        features = _features_for(
            db,
            app.full_name,
            app.email,
            app.ip_address,
            len(app.payload.encode("utf-8")) if app.payload else 0,
            app.program or "",
            app.submitted_at,
            exclude_id=app.id,
            phone=phone or app.phone,
            date_of_birth=dob,
            statement=statement,
        )
        X.append(features)
        # Prefer admin override label over automated rule-engine label
        label_str = override_map.get(app.id, app.status)
        y.append(LABEL_MAP.get(label_str, 0))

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

    # XGBoost needs labels 0..k-1 with no gaps. If a class is missing (e.g. no "captcha" rows),
    # remap the labels present and remember the mapping so predictions translate back.
    class_ids = [int(c) for c in unique_classes]
    y = np.array([class_ids.index(int(v)) for v in y])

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

    # No explicit objective: XGBClassifier picks binary or multi-class softprob from the labels present.
    model = XGBClassifier(
        n_estimators=100,
        max_depth=5,
        learning_rate=0.1,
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
        "class_distribution": {LABEL_NAMES[c]: int(np.sum(y == class_ids.index(int(c)))) for c in unique_classes},
        "class_ids": class_ids,
        "feature_names": FEATURE_NAMES,
        "admin_overrides": len(override_map),
        # Which inputs the model leaned on most (gain-based, sums to 1.0): explainability for the dashboard.
        "feature_importance": {
            name: round(float(score), 4) for name, score in zip(FEATURE_NAMES, model.feature_importances_)
        },
    }
    if test_accuracy is not None:
        result_meta["test_accuracy"] = test_accuracy
    # Keep "accuracy" key pointing to the most honest number available
    result_meta["accuracy"] = test_accuracy if test_accuracy is not None else train_accuracy
    joblib.dump(result_meta, MODEL_PATH)

    override_count = len(override_map)
    acc_label = (
        f"{test_accuracy * 100:.1f}% held-out accuracy"
        if test_accuracy is not None
        else f"{train_accuracy * 100:.1f}% training accuracy (too few samples for a test split)"
    )
    circularity_note = ""
    if override_count == 0:
        circularity_note = " ⚠️ No admin overrides — labels are from the rule engine (circular training)."
    elif override_count < len(samples) * 0.1:
        circularity_note = f" ⚠️ Only {override_count}/{len(samples)} labels from admin overrides — mostly circular."
    return {
        "trained": True,
        "samples": len(samples),
        "admin_overrides": override_count,
        "accuracy": round((test_accuracy or train_accuracy) * 100, 1),
        "train_accuracy": round(train_accuracy * 100, 1),
        "test_accuracy": round(test_accuracy * 100, 1) if test_accuracy is not None else None,
        "class_distribution": {LABEL_NAMES[c]: int(np.sum(y == class_ids.index(int(c)))) for c in unique_classes},
        "message": f"XGBoost trained on {len(samples)} samples ({override_count} admin-labeled) — {acc_label}.{circularity_note}",
    }


def predict(
    db: Session,
    full_name: str,
    email: str,
    ip_address: str,
    payload_size: int,
    program: str,
    at: datetime | None = None,
    phone: str = "",
    date_of_birth: str = "",
    statement: str = "",
) -> tuple[str | None, float | None]:
    """Predict the action class and confidence for a new submission.

    Returns (predicted_action, confidence) or (None, None) if not trained.
    """
    artifact = _load_model()
    if artifact is None:
        return None, None

    model = artifact["model"]
    features = np.array([_features_for(db, full_name, email, ip_address, payload_size, program, at, None, phone, date_of_birth, statement)])
    proba = model.predict_proba(features)[0]
    pred_class = int(np.argmax(proba))
    confidence = float(proba[pred_class])

    class_ids = artifact.get("class_ids", [0, 1, 2])
    return LABEL_NAMES.get(class_ids[pred_class], "allow"), round(confidence * 100, 1)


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
        "feature_importance": artifact.get("feature_importance", {}),
        "train_accuracy": artifact.get("train_accuracy"),
        "test_accuracy": artifact.get("test_accuracy"),
        "admin_overrides": artifact.get("admin_overrides", 0),
        # Honest label source: with no admin overrides the labels are the rule engine's own output.
        "label_source": "admin_overrides" if artifact.get("admin_overrides", 0) else "rule_engine (circular)",
    }
