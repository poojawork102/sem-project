# Data Flow Diagrams — AdmitShield

## Level 0 — Context Diagram

```
                          ┌─────────────┐
     Application data     │             │     Status response
  Applicant ─────────────►│ AdmitShield ├──────────────► Applicant
                          │   System    │
  Partner API ───────────►│             │     Decision (allow/captcha/block)
     Submission JSON      │             ├──────────────► Partner API
                          │             │
  Admin ─────────────────►│             │     Dashboard data, reports
     Login, overrides     │             ├──────────────► Admin
                          │             │
                          │             │◄─────────────── Cloudflare Turnstile
                          │             │  CAPTCHA verification
                          │             │
                          │             │◄─────────────── Google Gemini
                          └─────────────┘  Chatbot responses
```

## Level 1 — Major Processes

```
  ┌──────────┐         ┌──────────────────┐         ┌──────────────┐
  │ Applicant│         │  1. Portal       │         │   Database   │
  │          ├────────►│  Submission      ├────────►│  (SQLite /   │
  │          │ form    │  Handler         │ store   │  PostgreSQL) │
  └──────────┘ data    └────────┬─────────┘         └──────┬───────┘
                                │                          │
                       submission data              historical data
                                │                          │
                                ▼                          │
                     ┌──────────────────┐                  │
                     │  2. Security     │◄─────────────────┘
                     │  Pipeline        │  query features
                     │                  │
                     │  ┌────────────┐  │
                     │  │ 2a. Rule   │  │
                     │  │ Engine     │  │
                     │  └─────┬──────┘  │
                     │        │score    │
                     │  ┌─────▼──────┐  │
                     │  │ 2b. Isola- │  │
                     │  │ tion Forest│  │
                     │  └─────┬──────┘  │
                     │        │anomaly  │
                     │  ┌─────▼──────┐  │
                     │  │ 2c. XGBoost│  │
                     │  └─────┬──────┘  │
                     │        │predict  │
                     │  ┌─────▼──────┐  │
                     │  │ 2d. Agent  │  │
                     │  │ Consensus  │──┼──► action + reasoning chain
                     │  └────────────┘  │
                     └──────────────────┘
                                │
                       decision (allow/captcha/block)
                                │
                     ┌──────────▼─────────┐
                     │  3. CAPTCHA        │◄──── Cloudflare Turnstile
                     │  Enforcement       │      (verify token)
                     └──────────┬─────────┘
                                │
                     ┌──────────▼─────────┐
                     │  4. Status         │
                     │  Lookup            │──────► masked response
                     └────────────────────┘       to applicant


  ┌──────────┐         ┌──────────────────┐
  │  Admin   ├────────►│  5. Admin        │
  │          │ login   │  Dashboard       │
  │          │◄────────┤                  │
  └──────────┘ JWT     │  ┌────────────┐  │
                       │  │ 5a. Review │  │       ┌──────────────┐
                       │  │ & Override │──┼──────►│   Database   │
                       │  └────────────┘  │       └──────────────┘
                       │  ┌────────────┐  │
                       │  │ 5b. ML     │  │       ┌──────────────┐
                       │  │ Training   │──┼──────►│ Model files  │
                       │  └────────────┘  │       │ (.joblib)    │
                       │  ┌────────────┐  │       └──────────────┘
                       │  │ 5c. RAG    │  │
                       │  │ Chatbot    │──┼──────► Google Gemini
                       │  └────────────┘  │
                       │  ┌────────────┐  │
                       │  │ 5d. Reports│──┼──────► Chart images
                       │  └────────────┘  │
                       └──────────────────┘
```

## Level 2 — Security Pipeline Detail

```
  Submission data
        │
        ▼
  ┌─────────────────────────────────────────────────────┐
  │  Shared Feature Extraction (features.py)            │
  │                                                     │
  │  Queries:                                           │
  │  • IP frequency (same IP in last 24h)               │
  │  • Email duplicates (exact email match)             │
  │  • Name similarity (SequenceMatcher ≥ 0.90)         │
  │  • Temporal clustering (submissions in last hour)   │
  │  • Phone/DOB overlap (data-shuffling signals)       │
  │  • Payload analysis (statement reuse via hashing)   │
  │                                                     │
  │  Outputs:                                           │
  │  • 4-dim vector → Isolation Forest                  │
  │  • 8-dim vector → XGBoost                           │
  └────────────┬────────────────────────┬───────────────┘
               │                        │
     ┌─────────▼─────────┐    ┌─────────▼─────────┐
     │  Rule Engine       │    │  ML Models         │
     │                    │    │                    │
     │  IP score (0–40)   │    │  IF: anomaly score │
     │  Dup score (0–30)  │    │  (-1 to +1)        │
     │  Name score (0–15) │    │                    │
     │  Time score (0–15) │    │  XGB: allow/flag   │
     │  ─────────────     │    │  + confidence      │
     │  Total: 0–100      │    │                    │
     └─────────┬──────────┘    └─────────┬──────────┘
               │                         │
               └────────────┬────────────┘
                            │
                  ┌─────────▼──────────┐
                  │  Agent Consensus   │
                  │                    │
                  │  Rule score is     │
                  │  authoritative.    │
                  │  ML supplements.   │
                  │                    │
                  │  Action:           │
                  │  < 50 → allow      │
                  │  50–69 → captcha   │
                  │  ≥ 70 → block      │
                  │  (IP+dup → block)  │
                  │                    │
                  │  Output:           │
                  │  • Final action    │
                  │  • Risk score      │
                  │  • Reasoning chain │
                  │    (AgentStep[])   │
                  └────────────────────┘
```

## Data Stores

| Store | Technology | Contents |
|-------|-----------|----------|
| Application DB | SQLite (dev) / PostgreSQL (prod) | Applications, ActivityLog |
| ML Models | `.joblib` files in `data/models/` | Trained IF and XGB models |
| Reports | Generated charts in `reports/` | Weekly activity visualizations |
| Session | In-memory (rate limiters) | IP-based counters, login attempts |
