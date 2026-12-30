# Software Requirements Specification — AdmitShield

**Project:** Data Shuffling Attack Detection & Prevention System (DSADPS)  
**Product name:** AdmitShield  
**Version:** 1.0  
**Date:** December 2026  

---

## 1  Introduction

### 1.1 Purpose
AdmitShield protects online college-admission portals from data-shuffling attacks — coordinated submissions that reuse or slightly alter personal data (names, emails, phone numbers, dates of birth) to bypass duplicate-detection controls and flood the admissions pipeline with fraudulent applications.

### 1.2 Scope
The system provides:
- A public portal for genuine applicants to submit and track applications.
- An agentic security pipeline that scores every submission against deterministic rules and two ML models (Isolation Forest, XGBoost) before rendering a decision (allow / captcha / block).
- An admin dashboard for reviewing flagged applications, overriding decisions, training models, and viewing analytics.
- A RAG-powered chatbot for admissions staff to query detection results in natural language.

### 1.3 Definitions

| Term | Meaning |
|------|---------|
| Data-shuffling attack | Submitting many applications with minor variations in PII to evade deduplication |
| Risk score | 0–100 integer produced by the deterministic rule engine |
| Isolation Forest (IF) | Unsupervised anomaly-detection model (4 features) |
| XGBoost (XGB) | Supervised gradient-boosted classifier (8 features) |
| Agentic pipeline | Multi-step AI reasoning chain: rules → IF → XGB → consensus decision |
| RAG chatbot | Retrieval-augmented chatbot that grounds Gemini responses in detection rules and DB state |

### 1.4 References
- IEEE 830-1998 (SRS format)
- OWASP Top 10 (2021)
- Cloudflare Turnstile documentation

---

## 2  Overall Description

### 2.1 Product Perspective
AdmitShield is a self-contained web application. It does not replace an institution's student-information system; it sits in front of the portal as a security layer.

### 2.2 Product Functions
1. **Application submission** — accept applicant data via portal UI or partner API.
2. **Deterministic scoring** — IP frequency, duplicate email, name similarity, temporal clustering, phone/DOB overlap, payload analysis.
3. **ML scoring** — Isolation Forest anomaly score + XGBoost classification.
4. **Agentic decision** — combine rule score, IF score, and XGB prediction into a consensus action with an explainable reasoning chain.
5. **CAPTCHA enforcement** — Cloudflare Turnstile challenge for flagged submissions.
6. **Status lookup** — applicants check results via a 6-character reference code with rate limiting and PII masking.
7. **Admin dashboard** — review, override, train, cleanup, chat, analytics.
8. **Explainable AI (XAI) dashboard** — visual breakdown of risk signals, model agreement, and pipeline reasoning.

### 2.3 User Classes

| User | Description |
|------|-------------|
| Applicant | Submits one or more applications through the portal |
| Partner system | Submits applications via the `/v1/submissions` API |
| Admin | Reviews flagged applications, overrides decisions, trains models |

### 2.4 Operating Environment
- Python 3.11+, FastAPI, SQLAlchemy
- SQLite (development) / PostgreSQL (Docker production)
- Modern browser (Chrome, Firefox, Safari, Edge)

### 2.5 Constraints
- Single-process threading lock for submission serialization (not suitable for multi-worker deployment without external locking).
- In-memory rate limiting (resets on restart).
- CAPTCHA uses Cloudflare Turnstile test keys in development.

---

## 3  Functional Requirements

### 3.1 Submission Pipeline

| ID | Requirement |
|----|-------------|
| FR-01 | The system SHALL accept submissions containing: full name, email, IP address, and a payload (phone, DOB, program, personal statement). |
| FR-02 | The system SHALL derive the client IP server-side from `X-Forwarded-For` or the socket address. |
| FR-03 | The system SHALL compute a deterministic risk score (0–100) based on: IP frequency (0–40), duplicate email (0–30), name similarity (0–15), temporal clustering (0–15). |
| FR-04 | Name similarity score SHALL require at least one additional corroborating signal (IP, email domain, payload) before contributing to the risk score. |
| FR-05 | The system SHALL run the Isolation Forest model on 4 features and produce an anomaly score. |
| FR-06 | The system SHALL run the XGBoost model on 8 features and produce a classification prediction with confidence. |
| FR-07 | The final action SHALL be: allow (score < 50), captcha (50 ≤ score < 70), block (score ≥ 70 OR IP-over-limit AND duplicate). |
| FR-08 | The system SHALL prevent race conditions via a thread lock around the score-and-insert sequence. |
| FR-09 | The system SHALL deduplicate submissions using an idempotency key (UUID). |

### 3.2 CAPTCHA

| ID | Requirement |
|----|-------------|
| FR-10 | Submissions receiving a "captcha" action SHALL be presented with a Cloudflare Turnstile challenge. |
| FR-11 | The system SHALL verify the Turnstile token server-side before allowing resubmission. |
| FR-12 | If Turnstile keys are not configured, the CAPTCHA step SHALL be clearly labeled as "simulated". |

### 3.3 Status Lookup

| ID | Requirement |
|----|-------------|
| FR-13 | Applicants SHALL look up their application status using a 6-character reference code. |
| FR-14 | The response SHALL mask PII: abbreviated name, masked email, no phone/DOB/statement. |
| FR-15 | Status lookup SHALL be rate-limited to 10 requests per IP per minute. |

### 3.4 Admin Dashboard

| ID | Requirement |
|----|-------------|
| FR-16 | The admin SHALL authenticate via JWT (Bearer token in sessionStorage). |
| FR-17 | Login SHALL use constant-time comparison (`secrets.compare_digest`). |
| FR-18 | Login attempts SHALL be rate-limited to 5 per IP per minute. |
| FR-19 | The admin SHALL view paginated applications (default 50 per page). |
| FR-20 | The admin SHALL override any application's status with a reason. Override labels serve as ground truth for XGBoost retraining. |
| FR-21 | The admin SHALL trigger Isolation Forest and XGBoost training from the dashboard. |
| FR-22 | The admin SHALL trigger cleanup of confirmed-spam rows. Cleanup SHALL preserve audit trail rows. |
| FR-23 | The admin SHALL access a RAG chatbot that queries detection state via Gemini with PII masking. |

### 3.5 Explainable AI

| ID | Requirement |
|----|-------------|
| FR-24 | Each submission's decision SHALL include an agentic reasoning chain (AgentStep records). |
| FR-25 | The XAI dashboard SHALL visualize: individual risk signal breakdown, pipeline model agreement, and the reasoning chain. |

---

## 4  Non-Functional Requirements

| ID | Category | Requirement |
|----|----------|-------------|
| NFR-01 | Security | All user-supplied text SHALL be escaped before DOM insertion (XSS prevention via `esc()` helper). |
| NFR-02 | Security | CSP header SHALL restrict `script-src` to `'self'` and `https://challenges.cloudflare.com`. |
| NFR-03 | Security | The application SHALL fail at startup if JWT_SECRET or ADMIN_PASSWORD are set to default values. |
| NFR-04 | Security | The `/v1/submissions` API endpoint SHALL require an API key. |
| NFR-05 | Performance | ML models SHALL be loaded once and cached; reloaded only after retraining (mtime check). |
| NFR-06 | Performance | Feature extraction SHALL use a shared module with consolidated DB queries. |
| NFR-07 | Reliability | The Gemini chatbot SHALL use a circuit-breaker pattern with exponential backoff. |
| NFR-08 | Logging | All decisions, logins, overrides, and cleanup actions SHALL be logged with structured fields. |
| NFR-09 | Testing | The system SHALL maintain ≥ 90 automated tests covering security, logic, and regression. |
| NFR-10 | CI/CD | The CI pipeline SHALL run: ruff (lint), pytest, bandit (SAST), pip-audit, trivy (container scan), gitleaks (secrets). |

---

## 5  Data Model

### 5.1 Application Table
| Column | Type | Notes |
|--------|------|-------|
| id | Integer PK | Auto-increment |
| full_name | String | Applicant's full name |
| email | String | Lowercased for comparison |
| ip_address | String | Derived server-side |
| status | String | Action enum: allow, captcha, block |
| risk_score | Integer | 0–100 deterministic score |
| reference_code | String(6) | Hex lookup code |
| phone | String | From payload |
| program | String | Target program |
| payload | Text/JSON | Full submission payload |
| submitted_at | DateTime | UTC, timezone-aware |
| idempotency_key | String | UUID for deduplication |

### 5.2 ActivityLog Table
| Column | Type | Notes |
|--------|------|-------|
| id | Integer PK | Auto-increment |
| application_id | Integer FK | Links to Application |
| action | String | Rule engine action |
| final_action | String | Consensus action (may differ after override) |
| reasons | Text | JSON array of triggered rules |
| ai_score | Float | Isolation Forest anomaly score |
| created_at | DateTime | UTC, timezone-aware |

---

## 6  External Interfaces

| Interface | Protocol | Purpose |
|-----------|----------|---------|
| Portal UI | HTTPS (browser) | Applicant submission and status lookup |
| Admin UI | HTTPS (browser) | Dashboard for admissions staff |
| Partner API | HTTPS REST | `/v1/submissions` with API key auth |
| Cloudflare Turnstile | HTTPS | CAPTCHA verification |
| Google Gemini | HTTPS | RAG chatbot responses |
