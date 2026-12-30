"""Tests for the Cloudflare Turnstile CAPTCHA integration."""
from unittest.mock import patch

from app.config import settings

APPLICANT = {
    "full_name": "Test Captcha Student",
    "email": "captcha@example.com",
    "phone": "9876543210",
    "program": "Computer Science",
    "date_of_birth": "2004-05-15",
    "city": "Pune",
    "statement": "I want to study computer science and contribute to research.",
}


def _force_captcha(monkeypatch):
    """Set thresholds so any duplicate-ish submission lands in the captcha band."""
    monkeypatch.setattr(settings, "captcha_threshold", 0)
    monkeypatch.setattr(settings, "high_risk_threshold", 90)


def _submit(api):
    return api.post("/v1/portal/applications", json=APPLICANT)


class TestCaptchaConfigEndpoint:
    def test_returns_disabled_when_no_keys(self, api, monkeypatch):
        monkeypatch.setattr(settings, "turnstile_site_key", "")
        monkeypatch.setattr(settings, "turnstile_secret_key", "")
        resp = api.get("/v1/portal/captcha-config")
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False

    def test_returns_enabled_with_site_key(self, api, monkeypatch):
        monkeypatch.setattr(settings, "turnstile_site_key", "1x00000000000000000000AA")
        monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")
        resp = api.get("/v1/portal/captcha-config")
        data = resp.json()
        assert data["enabled"] is True
        assert data["site_key"] == "1x00000000000000000000AA"


class TestCaptchaSimulatedFlag:
    def test_simulated_when_no_turnstile_keys(self, api, monkeypatch):
        """With no Turnstile keys, captcha_simulated should be True."""
        _force_captcha(monkeypatch)
        monkeypatch.setattr(settings, "turnstile_site_key", "")
        monkeypatch.setattr(settings, "turnstile_secret_key", "")
        resp = _submit(api)
        assert resp.status_code == 200
        data = resp.json()
        assert data["action"] == "captcha"
        assert data["captcha_simulated"] is True

    def test_not_simulated_when_turnstile_configured(self, api, monkeypatch):
        """With Turnstile keys, captcha_simulated should be False."""
        _force_captcha(monkeypatch)
        monkeypatch.setattr(settings, "turnstile_site_key", "1x00000000000000000000AA")
        monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")
        resp = _submit(api)
        assert resp.status_code == 200
        data = resp.json()
        assert data["action"] == "captcha"
        assert data["captcha_simulated"] is False


class TestVerifyCaptchaEndpoint:
    def _get_captcha_submission(self, api, monkeypatch):
        _force_captcha(monkeypatch)
        monkeypatch.setattr(settings, "turnstile_site_key", "test-site-key")
        monkeypatch.setattr(settings, "turnstile_secret_key", "test-secret-key")
        resp = _submit(api)
        return resp.json()

    def test_verify_success(self, api, monkeypatch):
        result = self._get_captcha_submission(api, monkeypatch)
        with patch("app.captcha.httpx.post") as mock_post:
            mock_post.return_value.status_code = 200
            mock_post.return_value.json.return_value = {"success": True}
            mock_post.return_value.raise_for_status = lambda: None
            resp = api.post("/v1/portal/verify-captcha", json={
                "reference_code": result["reference_code"],
                "email": APPLICANT["email"],
                "turnstile_token": "valid-token-from-turnstile",
            })
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "verified"
        assert data["action"] == "allow"

    def test_verify_failure(self, api, monkeypatch):
        result = self._get_captcha_submission(api, monkeypatch)
        with patch("app.captcha.httpx.post") as mock_post:
            mock_post.return_value.status_code = 200
            mock_post.return_value.json.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
            mock_post.return_value.raise_for_status = lambda: None
            resp = api.post("/v1/portal/verify-captcha", json={
                "reference_code": result["reference_code"],
                "email": APPLICANT["email"],
                "turnstile_token": "bad-token-invalid-value",
            })
        assert resp.status_code == 400
        assert "invalid-input-response" in resp.json()["detail"]

    def test_verify_wrong_ref_code(self, api, monkeypatch):
        self._get_captcha_submission(api, monkeypatch)
        resp = api.post("/v1/portal/verify-captcha", json={
            "reference_code": "CAP-00000000-FFFFFF",
            "email": APPLICANT["email"],
            "turnstile_token": "some-token-value",
        })
        assert resp.status_code == 404

    def test_verify_not_configured(self, api, monkeypatch):
        """When turnstile_secret_key is empty, verify should fail."""
        _force_captcha(monkeypatch)
        monkeypatch.setattr(settings, "turnstile_site_key", "")
        monkeypatch.setattr(settings, "turnstile_secret_key", "")
        resp = _submit(api)
        result = resp.json()
        resp2 = api.post("/v1/portal/verify-captcha", json={
            "reference_code": result["reference_code"],
            "email": APPLICANT["email"],
            "turnstile_token": "some-token-value",
        })
        assert resp2.status_code == 400
        assert "not configured" in resp2.json()["detail"]


class TestCSPAllowsTurnstile:
    def test_csp_includes_turnstile_domain(self, api):
        resp = api.get("/")
        csp = resp.headers.get("content-security-policy", "")
        assert "https://challenges.cloudflare.com" in csp
        assert "frame-src https://challenges.cloudflare.com" in csp


class TestVerifyHuman:
    """QR landing page check: the server, not the browser, validates the Turnstile token."""

    def test_valid_token_is_accepted(self, api, monkeypatch):
        with patch("app.captcha.httpx.post") as mock_post:
            mock_post.return_value.json.return_value = {"success": True}
            mock_post.return_value.raise_for_status = lambda: None
            resp = api.post("/v1/portal/verify-human", json={"turnstile_token": "valid-token-from-turnstile"})
        assert resp.status_code == 200 and resp.json() == {"status": "verified"}

    def test_failed_token_is_rejected(self, api):
        with patch("app.captcha.httpx.post") as mock_post:
            mock_post.return_value.json.return_value = {"success": False, "error-codes": ["invalid-input-response"]}
            mock_post.return_value.raise_for_status = lambda: None
            resp = api.post("/v1/portal/verify-human", json={"turnstile_token": "bad-token-from-turnstile"})
        assert resp.status_code == 400
