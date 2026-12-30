"""ML shuffling features, saved reasoning chain, block threshold and all-time KPI totals."""
import json
from datetime import datetime, timedelta, timezone

import joblib

from app import ml_agent, xgboost_agent
from app.detector import choose_action
from app.features import (
    ISOLATION_FOREST_FEATURE_NAMES,
    XGBOOST_FEATURE_NAMES,
    isolation_forest_features,
    phone_reuse,
    shuffling_features,
    xgboost_features,
)
from app.models import ActivityLog, Application

STATEMENT = "I want to study computer science because I love building secure software systems."


def add_app(db, **kw):
    payload = {"phone": kw.pop("phone", "9876543210"), "date_of_birth": kw.pop("dob", "2005-05-05"), "statement": kw.pop("statement", STATEMENT)}
    row = Application(
        full_name=kw.pop("name", "Asha Verma"), email=kw.pop("email", "a@example.com"),
        ip_address="10.0.0.1", status="allow", phone=payload["phone"], payload=json.dumps(payload),
        submitted_at=kw.pop("at", datetime.now(timezone.utc) - timedelta(hours=1)),
    )
    db.add(row)
    db.commit()
    return row


def test_feature_vectors_have_shuffling_dimensions(db_factory):
    with db_factory() as db:
        now = datetime.now(timezone.utc)
        assert len(isolation_forest_features(db, "A B", "x@y.com", "1.1.1.1", 10, now)) == len(ISOLATION_FOREST_FEATURE_NAMES) == 7
        assert len(xgboost_features(db, "A B", "x@y.com", "1.1.1.1", 10, "CS", now)) == len(XGBOOST_FEATURE_NAMES) == 11


def test_shuffling_features_detect_reused_phone_dob_and_statement(db_factory):
    with db_factory() as db:
        add_app(db)
        now = datetime.now(timezone.utc)
        reused = shuffling_features(db, "(987) 654-3210", "2005-05-05", STATEMENT, now)
        fresh = shuffling_features(db, "9000000001", "1999-01-01", "Completely different words about gardening and pottery classes.", now)
    assert reused[0] == 1.0 and reused[1] == 1.0 and reused[2] > 0.95
    assert fresh[0] == 0.0 and fresh[1] == 0.0 and fresh[2] < 0.6


def test_row_never_matches_itself(db_factory):
    with db_factory() as db:
        row = add_app(db)
        assert phone_reuse(db, row.phone, row.submitted_at, exclude_id=row.id) == 0.0
        assert phone_reuse(db, row.phone, row.submitted_at) == 0.0  # strictly-earlier rows only


def test_xgboost_learns_from_shuffling_features(db_factory):
    """Rows differing ONLY in shuffling signals still train and predict end-to-end."""
    with db_factory() as db:
        for i in range(20):
            add_app(db, name=f"Person {i}", email=f"p{i}@example.com", phone=f"90000000{i:02d}", dob=f"2004-01-{i + 1:02d}",
                    statement=f"Unique statement number {i} about topic {i * 7} and subject {i * 13}.",
                    at=datetime.now(timezone.utc) - timedelta(days=2, minutes=i))
        for i in range(15):
            row = add_app(db, name=f"Shuffler {i}", email=f"s{i}@example.com", phone="9876543210", dob="2005-05-05",
                          at=datetime.now(timezone.utc) - timedelta(hours=1, minutes=i))
            row.status = "block"
        db.commit()
        result = xgboost_agent.train(db)
        assert result["trained"]
        status = xgboost_agent.status()
        assert "phone_reuse" in status["feature_importance"]
        assert status["label_source"].startswith("rule_engine")
        pred, conf = xgboost_agent.predict(db, "New Person", "new@example.com", "10.0.0.9", 200, "", None,
                                           "9876543210", "2005-05-05", STATEMENT)
        assert pred == "block", (pred, conf)  # reused phone+DOB+statement must look like the blocked class


def test_stale_model_with_old_feature_count_is_ignored(db_factory):
    """A model saved before the shuffling features existed must not crash predictions."""
    joblib.dump({"model": object(), "feature_names": ["a", "b", "c", "d"], "samples": 1}, xgboost_agent.MODEL_PATH)
    joblib.dump({"model": object(), "samples": 1}, ml_agent.MODEL_PATH)
    with db_factory() as db:
        assert xgboost_agent.predict(db, "A B", "a@b.com", "1.1.1.1", 10, "CS") == (None, None)
        assert ml_agent.assess(db, "A B", "a@b.com", "1.1.1.1", 10)[1] == "not_trained"
        assert ml_agent.status(db)["trained"] is False


def test_block_threshold_is_inclusive():
    assert choose_action(80) == "block"
    assert choose_action(79.99) == "captcha"
    assert choose_action(40) == "captcha"
    assert choose_action(39.99) == "allow"


def test_reasoning_chain_is_saved_and_served_to_admin(api, admin_headers, db_factory):
    body = {"full_name": "Asha Verma", "email": "asha@example.com", "phone": "9999999999", "program": "BTech CSE",
            "date_of_birth": "2005-01-01", "city": "Pune", "statement": STATEMENT}
    assert api.post("/v1/portal/applications", json=body).status_code == 200
    with db_factory() as db:
        chain = db.query(ActivityLog).first().reasoning_chain
    assert [s["agent"] for s in chain] == ["RuleEngine", "IsolationForest", "XGBoost", "DecisionAggregator"]
    items = api.get("/v1/admin/applications", headers=admin_headers).json()["items"]
    assert items[0]["reasoning_chain"][0]["agent"] == "RuleEngine"


def test_summary_reports_all_time_counts_beyond_one_page(api, admin_headers, db_factory):
    with db_factory() as db:
        for i in range(60):
            db.add(ActivityLog(full_name=f"N{i}", email=f"n{i}@x.com", ip_address="1.1.1.1", risk_score=0.0,
                               suggested_action="allow", final_action="allow" if i < 45 else "block", reasons=[],
                               created_at=datetime.now(timezone.utc) - timedelta(days=30)))
        db.commit()
    summary = api.get("/v1/admin/reports/summary", headers=admin_headers).json()
    assert summary["all_time"]["total"] == 60
    assert summary["all_time"]["by_action"] == {"allow": 45, "captcha": 0, "block": 15}


def test_oversized_request_body_is_rejected_with_413(api):
    big = {"full_name": "A B", "email": "a@b.com", "padding": "x" * 70_000}
    assert api.post("/v1/portal/applications", json=big).status_code == 413


def test_static_assets_must_revalidate(api):
    assert api.get("/static/js/portal.js").headers["cache-control"] == "no-cache"


def test_ip_below_limit_still_explains_its_score(api, db_factory):
    from app.config import settings
    from app.detector import analyse_submission
    with db_factory() as db:
        for i in range(settings.rapid_submission_limit - 1):
            db.add(Application(full_name=f"Zed Q{i}x", email=f"z{i}@e.com", ip_address="8.8.8.8", status="allow", payload="{}",
                               submitted_at=datetime.now(timezone.utc) - timedelta(seconds=10)))
        db.commit()
        score, reasons = analyse_submission(db, "Mia Roy", "mia@e.com", "8.8.8.8", phone="", date_of_birth="", statement="")
    assert score > 0 and any("adds" in r and "points" in r for r in reasons), (score, reasons)


def test_models_train_automatically_and_old_records_are_rescored(api, admin_headers, db_factory):
    """Fresh deployment: no manual 'Train' click needed, and earlier records are not left 'skipped'."""
    base = datetime.now(timezone.utc) - timedelta(days=1)
    with db_factory() as db:
        for i in range(34):  # enough approved rows for both models, created BEFORE any model exists
            row = add_app(db, name=f"Student Number{i}", email=f"s{i}@example.com", phone=f"90000000{i:02d}", dob=f"2004-01-{i % 28 + 1:02d}", statement=f"Unique statement number {i} about my goals {i * 7919}", at=base + timedelta(minutes=i))
            if i % 9 == 0:
                row.status = "block"  # XGBoost needs at least two classes to learn from
            db.add(ActivityLog(application_id=row.id, full_name=row.full_name, email=row.email, ip_address=row.ip_address,
                               risk_score=1.0, ai_status="not_trained", suggested_action=row.status, final_action=row.status, reasons=[],
                               reasoning_chain=[{"agent": "RuleEngine", "verdict": "pass", "detail": "x"},
                                                {"agent": "IsolationForest", "verdict": "not_trained", "detail": "Model not trained yet — skipped"},
                                                {"agent": "XGBoost", "verdict": "skipped", "detail": "Model not trained yet — skipped"},
                                                {"agent": "DecisionAggregator", "verdict": "allow", "detail": "d"}], created_at=row.submitted_at))
        db.commit()
    assert not ml_agent.MODEL_PATH.exists()
    body = {"full_name": "Asha Verma", "email": "asha@example.com", "phone": "9999999999", "program": "BTech CSE",
            "date_of_birth": "2005-01-01", "city": "Pune", "statement": STATEMENT}
    assert api.post("/v1/portal/applications", json=body).status_code == 200
    assert ml_agent.MODEL_PATH.exists() and xgboost_agent.MODEL_PATH.exists()  # trained by itself
    with db_factory() as db:
        logs = db.query(ActivityLog).all()
        assert all(log.ai_anomaly_score is not None and log.xgb_prediction for log in logs)
        assert all(log.final_action == db.get(Application, log.application_id).status and log.risk_score == 1.0 for log in logs[:-1])  # decisions untouched
        old = logs[0]
        steps = {s["agent"]: s for s in old.reasoning_chain}
        assert steps["IsolationForest"]["verdict"] in ("normal", "anomaly")
        assert "decision unchanged" in steps["XGBoost"]["detail"]
        newest = logs[-1]
        assert {s["agent"]: s["verdict"] for s in newest.reasoning_chain}["XGBoost"] != "skipped"


# ---- QA-report regressions ----------------------------------------------------------------------

def portal_body(name="Asha Verma", email="asha@example.com", **kw):
    body = {"full_name": name, "email": email, "phone": kw.pop("phone", "9999999999"), "program": "BTech CSE",
            "date_of_birth": kw.pop("dob", "2005-01-01"), "city": "Pune", "statement": kw.pop("statement", STATEMENT)}
    body.update(kw)
    return body


def test_isolation_forest_alone_does_not_challenge_a_normal_applicant(api, monkeypatch):
    from app import submission
    monkeypatch.setattr(submission, "assess_ai", lambda *a, **k: (92.0, "anomaly"))
    monkeypatch.setattr(submission, "xgb_predict", lambda *a, **k: ("allow", 99.0))
    assert api.post("/v1/portal/applications", json=portal_body()).json()["action"] == "allow"


def test_both_models_agreeing_still_escalates_to_captcha(api, monkeypatch):
    from app import submission
    monkeypatch.setattr(submission, "assess_ai", lambda *a, **k: (92.0, "anomaly"))
    monkeypatch.setattr(submission, "xgb_predict", lambda *a, **k: ("captcha", 80.0))
    assert api.post("/v1/portal/applications", json=portal_body("Ravi Kumar", "ravi@example.com")).json()["action"] == "captcha"


def test_similar_statement_on_a_shared_ip_is_not_blocked(api, db_factory):
    """Genuine students on one campus network often write alike; that must not mean BLOCK."""
    similar = STATEMENT.replace("love", "enjoy")  # about 95% similar but not an identical copy
    with db_factory() as db:
        add_app(db, name="Old Applicant", email="old@example.com", phone="9000000001", dob="2003-03-03", statement=STATEMENT)
        db.query(Application).update({Application.ip_address: "testclient"})
        db.commit()
    for i in range(4):  # push the IP past its per-minute limit
        api.post("/v1/portal/applications", json=portal_body(f"Student Number{i}", f"s{i}@example.com", phone=f"91000000{i:02d}", dob=f"2004-04-{i + 1:02d}", statement=f"Totally different statement {i} about my interest in robotics and design."))
    result = api.post("/v1/portal/applications", json=portal_body("Kavya Menon", "kavya@example.com", phone="9222222222", dob="2004-05-05", statement=similar)).json()
    assert result["action"] != "block"


def test_reused_email_is_never_silently_allowed(api, db_factory, monkeypatch):
    from unittest.mock import patch
    monkeypatch.setattr("app.config.settings.turnstile_site_key", "site")
    monkeypatch.setattr("app.config.settings.turnstile_secret_key", "secret")
    first = api.post("/v1/portal/applications", json=portal_body("Asha Verma", "same@example.com")).json()
    second = api.post("/v1/portal/applications", json=portal_body("Someone Else", "same@example.com", phone="9111111111", dob="2003-02-02", statement="A completely different personal statement about marine biology research.")).json()
    assert first["action"] == "allow" and second["action"] == "captcha"
    with db_factory() as db:
        log = db.query(ActivityLog).filter(ActivityLog.email == "same@example.com").order_by(ActivityLog.id.desc()).first()
        assert any("Email exactly matches" in r for r in log.reasons)
    with patch("app.captcha.httpx.post") as mock_post:
        mock_post.return_value.json.return_value = {"success": True}
        mock_post.return_value.raise_for_status = lambda: None
        verified = api.post("/v1/portal/verify-captcha", json={"reference_code": second["reference_code"], "email": "same@example.com", "turnstile_token": "valid-token-from-turnstile"})
    assert verified.json()["status"] == "held_for_review"
    status = api.post("/v1/portal/application-status", json={"reference_code": second["reference_code"], "email": "same@example.com"}).json()
    assert status["stage"] == "verification" and "raw_status" not in status


def test_names_with_markup_are_rejected(api):
    assert api.post("/v1/portal/applications", json=portal_body("<img src=x onerror=alert(1)>", "x@example.com")).status_code == 422
    assert api.post("/v1/portal/applications", json=portal_body("Zoë O'Brien-Lee", "zoe@example.com")).status_code == 200


def test_override_is_kept_in_the_reasoning_chain_and_note_is_served(api, admin_headers, db_factory):
    api.post("/v1/portal/applications", json=portal_body())
    with db_factory() as db:
        activity_id = db.query(ActivityLog).first().id
    r = api.put(f"/v1/admin/activity/{activity_id}/override", json={"action": "block", "note": "Verified by phone: fraudulent"}, headers=admin_headers)
    assert r.status_code == 200
    item = api.get("/v1/admin/applications", headers=admin_headers).json()["items"][0]
    assert item["admin_note"] == "Verified by phone: fraudulent"
    last = item["reasoning_chain"][-1]
    assert last["agent"] == "AdminOverride" and last["verdict"] == "block" and "fraudulent" in last["detail"]
    assert item["reasoning_chain"][0]["agent"] == "RuleEngine"  # original steps are kept


def test_interactive_docs_are_off_by_default(api):
    assert api.get("/docs").status_code == 404
    assert api.get("/openapi.json").status_code == 404
