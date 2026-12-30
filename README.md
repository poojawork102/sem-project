# AdmitShield — Admissions Security

An **agentic AI security system** for college admissions that detects and prevents data-shuffling attacks, duplicate submissions, and bot floods in real time.

Every application passes through a multi-layer pipeline: deterministic rule scoring → Isolation Forest anomaly detection → XGBoost classification → Cloudflare Turnstile CAPTCHA enforcement → human-in-the-loop admin override. Decisions are explainable, auditable, and logged.

## Architecture

```
┌─────────────┐   POST /v1/portal/applications   ┌──────────────────────────┐
│  Applicant  │ ──────────────────────────────► │      FastAPI Server       │
│   Portal    │ ◄────────────────────────────── │                          │
└─────────────┘   { ref_code, action, score }    │  ┌────────────────────┐  │
                                                  │  │  Rule Engine       │  │
┌─────────────┐   POST /v1/submissions            │  │  (IP + dup + vel)  │  │
│  External   │ ──────────────────────────────► │  └────────┬───────────┘  │
│  System     │   X-API-Key header               │           ▼              │
└─────────────┘                                   │  ┌────────────────────┐  │
                                                  │  │  Isolation Forest  │  │
┌─────────────┐   JWT auth                       │  │  (anomaly score)   │  │
│   Admin     │ ──────────────────────────────► │  └────────┬───────────┘  │
│  Dashboard  │ ◄────────────────────────────── │           ▼              │
└─────────────┘   paginated apps, activity,      │  ┌────────────────────┐  │
                  reports, overrides              │  │  XGBoost           │  │
                                                  │  │  (classification)  │  │
                                                  │  └────────┬───────────┘  │
                                                  │           ▼              │
                                                  │  ┌────────────────────┐  │
                                                  │  │  Action Engine     │  │
                                                  │  │  allow/captcha/    │  │
                                                  │  │  block + Turnstile │  │
                                                  │  └────────────────────┘  │
                                                  │                          │
                                                  │  SQLite (dev) / Postgres │
                                                  └──────────────────────────┘
```

## Tech Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+, FastAPI, SQLAlchemy ORM |
| ML Pipeline | scikit-learn Isolation Forest, XGBoost |
| CAPTCHA | Cloudflare Turnstile (test keys for dev) |
| Chatbot | Google Gemini with PII masking |
| Auth | JWT (sessionStorage), rate-limited login |
| Database | SQLite (dev), PostgreSQL 16 (Docker) |
| CI/CD | GitHub Actions — ruff, pytest, bandit, pip-audit, Trivy, gitleaks |
| Containerisation | Docker (non-root, healthcheck), docker-compose |

## Features

**Security pipeline (agentic, multi-step):**
- Per-IP rate limiting (3/min signal, configurable)
- Duplicate detection (email match + 90% name similarity with secondary signal)
- Traffic velocity scoring (5-min rolling window)
- Isolation Forest unsupervised anomaly detection (4 features)
- XGBoost supervised classification (8 features, trained on admin-override labels)
- Cloudflare Turnstile CAPTCHA enforcement on medium-risk submissions
- Explainable risk score: IP 40% + duplicate 30% + velocity 30%
- Thread-safe submission lock to prevent race conditions

**Admin dashboard:**
- Real-time application feed with risk scores, AI predictions, XAI breakdown
- Admin override with audit trail (old → new action logged)
- Paginated application list (50/page, configurable)
- Activity log, daily CSV reports, weekly trend charts
- Safe cleanup (only confirmed-spam rows deletable, audit rows preserved)
- RAG-powered chatbot (Gemini + detection rules context, PII masked)

**DevSecOps:**
- CI pipeline: linting (ruff), SAST (bandit), dependency audit (pip-audit), container scan (Trivy), secret detection (gitleaks)
- Pre-commit hooks for local development
- Structured logging (`admitshield.*` hierarchy)
- CSP headers (`script-src 'self' https://challenges.cloudflare.com`)
- XSS prevention via `esc()` helper + `textContent` rendering
- Idempotency keys to prevent duplicate submissions

## Run Locally

```cmd
cd sem-project
py -3.11 -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` — set a strong `JWT_SECRET` and a non-default `ADMIN_PASSWORD`. **The server refuses to start with placeholder values.**

```cmd
uvicorn app.main:app --reload
```

| URL | Purpose |
| --- | --- |
| `http://127.0.0.1:8000/` | Applicant portal |
| `http://127.0.0.1:8000/admin` | Admin dashboard (login required) |
| `http://127.0.0.1:8000/docs` | Swagger API docs |

### Simulate traffic

```cmd
python scripts/simulate_normal_traffic.py --count 25
python scripts/simulate_attack.py --attack --count 6 --api-key YOUR_KEY
```

### Train the AI models

The Isolation Forest needs ≥20 normal submissions. After seeding normal traffic, log in to the dashboard and click **Train AI agent**. Run an attack simulation to see anomaly scores and XGBoost predictions.

Admin overrides are used as ground-truth labels for XGBoost retraining, making the system improve from human corrections.

### Run tests

```cmd
python -m pytest
```

91 tests covering: allow/captcha/block paths, IP escalation, duplicate detection, auth (401 without token), XSS regression, cleanup safety, pagination.

## Docker

```cmd
docker compose up --build
```

Runs FastAPI + PostgreSQL 16. Container uses a non-root user and has a `/health` endpoint. Set `POSTGRES_PASSWORD` in `.env`.

## Project Structure

```
app/
├── main.py              # App factory, lifespan, CSP middleware
├── config.py            # Pydantic settings, secret validation
├── models.py            # SQLAlchemy models, Action enum
├── database.py          # Engine, session, schema management
├── routers/
│   ├── auth.py          # Login, JWT, rate limiting
│   ├── portal.py        # Public portal, submissions, CAPTCHA, status
│   └── admin.py         # Dashboard, overrides, reports, cleanup
├── submission.py        # Core decision pipeline (rules → ML → action)
├── detector.py          # Rule-based scoring engine
├── features.py          # Shared feature extraction (IF + XGBoost)
├── ml_agent.py          # Isolation Forest training + prediction
├── xgboost_agent.py     # XGBoost training + prediction
├── chatbot.py           # Gemini RAG chatbot with PII masking
├── reports.py           # CSV generation + trend charts
└── static/
    ├── index.html        # Admin dashboard page
    ├── portal.html       # Applicant portal page
    ├── css/              # design-system.css, admin.css, portal.css
    └── js/               # admin.js, portal.js, api.js, chatbot.js
scripts/
├── simulate_normal_traffic.py   # Faker-based normal submissions
├── simulate_attack.py           # Attack pattern simulator
├── seed_data.py                 # Bulk seed via submission pipeline
└── import_csv.py                # CSV import via submission pipeline
tests/
├── conftest.py                  # TestClient + in-memory SQLite
├── test_logic.py                # Core pipeline tests
├── test_phase1_security.py      # Security-focused tests
└── test_xss_escaping.py         # XSS regression tests
```

## Security Notes

- Risk scores and reasons are admin-only; applicants see only the outcome and a 6-hex reference code.
- Login attempts and status lookups are rate-limited per IP (in-memory, reset on restart).
- Admin token lives in `sessionStorage` (cleared on tab close). Production should use HttpOnly cookies + CSRF.
- The submission pipeline uses a thread lock to prevent count-then-insert race conditions (single worker; use a DB lock for multi-worker).
- The chatbot masks applicant names before sending to Gemini. Do not enable with real applicant data without consent.

## Known Limitations

- **Single-process lock**: The thread lock in `submission.py` works for a single uvicorn worker. Multi-worker deployments need a database-level advisory lock.
- **In-memory rate limiting**: Rate limit counters reset on server restart and are per-process. Production should use Redis.
- **No Alembic migrations**: Schema changes use `ensure_schema` with ALTER TABLE. Production databases should use proper migrations.
- **XGBoost training data**: The model trains on the same database it predicts on. A held-out 80/20 split is used, but a truly separate validation set would be better.
- **CAPTCHA test keys**: Development uses Cloudflare Turnstile test keys that always pass. Replace with real site/secret keys for production.

## License

[MIT](LICENSE)
