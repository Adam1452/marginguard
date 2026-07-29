# MarginGuard — Full Project Plan for Claude Code

**Tagline:** An open-source, self-hosted proxy that shows AI SaaS founders which customers, features, and agent loops are destroying their margins — plus a hosted dashboard for the trend analysis they can't get locally.

**Owner:** Adam Omar Musa
**Build budget:** 5–10 hrs/week
**Target:** A couple hundred euros/month in recurring revenue from the hosted tier
**Distribution model:** Open-source core (trust by transparency) + paid hosted analytics (recurring revenue)

**How to use this document with Claude Code:** This file is written in build order. Feed it one phase at a time — paste the relevant `## Phase N` section plus §3 (Data Model) and §4 (Architecture) as context, and ask Claude Code to implement exactly that phase's checklist, nothing beyond it. Review every migration and every piece of code that touches money calculations or telemetry filtering before moving to the next phase — those are the two places where a subtle bug is either expensive or trust-breaking.

---

## 0. Product Thesis (read first — this decides every technical choice below)

**The problem:** Small AI SaaS companies (roughly £1,000–£30,000/month in model API spend, no dedicated infra engineer) price their product with a flat subscription, but usage cost varies wildly per customer. A heavy user, a runaway agent loop, or an inefficient feature can silently turn a profitable customer into a loss-making one — and the founder usually finds out at the end of the month, if at all.

**The wedge:** Not "reduce your tokens" (crowded — Helicone, Portkey, LiteLLM, Kong already do generic AI gateway functionality). The wedge is **per-customer, per-feature margin visibility and enforcement**, positioned as a business tool, not an infra tool.

**The trust constraint that shapes the architecture:** A solo developer with no company, no SOC 2, and no track record asking a company to route live API traffic and API keys through their servers is a hard sell. The chosen architecture removes this objection structurally rather than persuasively:

- The proxy that touches API keys, prompts, and responses is **open source and self-hosted** — it never leaves the customer's own infrastructure. They can read every line before deploying it.
- Only **aggregated cost telemetry** (numbers, never content) is ever sent to the hosted dashboard, and the code path that decides what gets sent is itself part of the open-source, auditable layer.
- Revenue comes from the **analytics and intelligence layer** on top — trend history, anomaly detection, benchmarking, alerting — which is legitimately hard to replicate locally and legitimately fine to gate behind a subscription.

**Why this beats a closed-source proxy:** distribution. An open-source repo gets found on GitHub, gets starred, gets deployed by a developer in twenty minutes with zero sales conversation. The trust objection never comes up because there's nothing to trust — they have the source. This is the same open-core model as Sentry, PostHog, and Plausible.

---

## 1. Scope

### 1.1 In scope for v1

- An **OpenAI-compatible proxy** (Python), open source, self-hosted via Docker or pip
- Per-request cost calculation, tagged by customer/feature/plan metadata the founder supplies
- Hard budget enforcement per customer and per feature, with configurable policies at usage thresholds
- Agent-loop detection (repeated identical tool calls with no state progression)
- Duplicate / near-duplicate request detection within a short time window
- **Local-only mode**: fully usable with zero connection to any hosted service — this must genuinely work standalone, not be artificially crippled, or the open-source trust story collapses
- Optional telemetry export: aggregated, content-free cost events sent to the hosted dashboard
- A **hosted dashboard** (Django + React): per-customer margin view, cost trends, alerts, anomaly detection, benchmarking
- Stripe billing for the hosted tier
- **OpenAI first, Anthropic second** — same adapter pattern, proves it generalises

### 1.2 Explicitly out of scope for v1

| Feature | Status | Why |
|---|---|---|
| Semantic caching of responses | Out (v2 candidate) | Requires seeing request content centrally — reintroduces the trust problem; cross-customer leakage risk if done carelessly |
| Automatic prompt compression/rewriting | Out (v2 candidate) | Compression can break provider prefix caching and silently reduce quality — needs a dedicated quality-preservation layer before it's safe to ship |
| Full model routing (auto-picking cheaper models) | Out (v2 candidate) | Requires quality evaluation per task type; easy to get wrong and erode trust |
| Providers beyond OpenAI + Anthropic | Out | Two adapters prove the pattern; more is marginal effort for v1's audience |
| Enterprise SSO, RBAC, audit logs | Out | Not needed until an enterprise customer asks, and they won't be your first customer |
| A generic "AI observability" platform (traces, evals, prompt management) | **Out, permanently** | Deliberate positioning boundary — going here means competing directly with Helicone/Portkey on their turf instead of owning the margin-protection niche |
| Mobile app | Out | Not relevant to this audience |
| On-the-fly context pruning | Out (v2 candidate) | Same trust/quality concerns as compression |

### 1.3 Success criteria (business, not technical)

| Metric | Target | Timeframe |
|---|---|---|
| GitHub stars on the open-source proxy | 50+ | 3 months post-launch |
| Self-hosted deployments (anonymous opt-in ping only, off by default) | 20+ | 3 months |
| Hosted dashboard signups | 15+ | 3 months |
| Paying Team-tier customers | 4–5 | 4–6 months |
| MRR | €150–300 | 6 months |

### 1.4 Kill / pivot criteria

- If after 6 weeks of the proxy being public it has under 10 GitHub stars and zero inbound interest despite posting in 3+ relevant communities (Indie Hackers, r/SaaS, relevant Discord/Slack, Show HN) — the positioning or distribution is wrong, not the code. Fix messaging before writing more features.
- If self-hosted users report noticeable added latency (>50ms p95) despite optimisation — hard blocker, fix before any new feature work.
- If nobody who deploys the proxy locally ever asks about the hosted dashboard — the analytics layer isn't the value people want; rethink pricing/positioning, not dashboard features.

---

## 2. Technology Stack (and why, deliberately)

| Layer | Choice | Why |
|---|---|---|
| Proxy language | **Python 3.12** | Your strongest language; async via `httpx`/`asyncio` is mature enough for a proxy workload |
| Proxy framework | **FastAPI** | Async-native, minimal overhead — the one place in this whole project where FastAPI beats Django, because request latency directly matters and Django's sync-first, ORM-heavy request cycle is the wrong tool for a hot-path proxy |
| Proxy local storage | **SQLite** (default) or **Postgres** (opt-in) | SQLite = zero-config, works out of the box for `docker compose up`; Postgres option for teams with real volume |
| Proxy packaging | **PyPI package + Docker image** | Two install paths: `pip install marginguard` for direct integration, or `docker run` for an isolated proxy service |
| Hosted backend | **Django 5 + Django REST Framework** | You know it well; the hosted dashboard is a normal CRUD + auth + billing app — Django's strength — and its admin panel is a free internal tool |
| Hosted database | **PostgreSQL 16** | Relational data, time-series cost events |
| Hosted async/scheduled jobs | **Celery + Redis** | Nightly anomaly detection, benchmarking aggregation, alert emails |
| Hosted frontend | **React + TypeScript + Vite** | Your stack; dashboard with charts and tables |
| Charts | **Recharts** | Cost trend lines, margin breakdowns |
| Auth (hosted dashboard) | **Django sessions for humans + DRF API-key auth for telemetry uploads** | Founders log into the dashboard normally; their self-hosted proxy authenticates uploads with a project API key |
| Billing | **Stripe** (Checkout + Customer Portal + Webhooks) | Standard subscription billing, minimal custom code |
| Proxy ↔ Dashboard transport | **HTTPS POST, batched, retried, queued locally on failure** | Telemetry must never block or crash the proxy if the dashboard is unreachable |
| CI | **GitHub Actions** | Lint, test, build Docker image, publish to PyPI on tag |
| Deployment (hosted dashboard) | **Docker Compose on Hetzner (EU) or Railway** | Small VPS is enough; EU data residency matters for a product touching company cost data |
| Docs | **`mkdocs` in the repo's `docs/` folder** | Open-source projects live or die by documentation quality |
| Monitoring (your hosted service) | **Sentry free tier + Better Uptime** | You need to know before your customers do if the dashboard or ingestion API goes down |

**Deliberately not using:**
- LangChain — this is a proxy and a dashboard, not an LLM application; no orchestration complexity that benefits from it
- Neo4j / graph databases — no graph structure here
- Kubernetes — one VPS is enough at this scale
- A generic API gateway framework (Kong, Tyk) as the base — building directly in FastAPI gives full control over the cost-calculation hot path, which is the actual product

---

## 3. Data Model

### 3.1 Open-source proxy (local storage — SQLite/Postgres, lives in customer's infra)

**`requests` table** — one row per proxied API call:

```
id                  UUID
customer_id         str            # the founder's own end-customer ID, passed as metadata
feature             str            # e.g. "document_summary", "chat_reply"
plan                str, nullable  # e.g. "starter", "pro" — for budget lookup
provider            enum: OPENAI | ANTHROPIC
model               str            # e.g. "gpt-4o", "claude-sonnet-5"
input_tokens        int
output_tokens       int
cost_usd            decimal
latency_ms          int
tool_calls          JSONB          # list of {name, args_hash, timestamp} for loop detection
status              enum: OK | BLOCKED_BUDGET | BLOCKED_LOOP | ERROR
error_detail        text, nullable
occurred_at         datetime
```

**`budgets` table** — configured by the founder:

```
id                  UUID
scope               enum: CUSTOMER | FEATURE | GLOBAL
scope_id            str            # customer_id or feature name; null for GLOBAL
period              enum: DAILY | MONTHLY
max_cost_usd        decimal
policy_70           enum: NONE | CHEAPER_MODEL | ALERT_ONLY   # v1: ALERT_ONLY and NONE only; CHEAPER_MODEL is v2 (needs routing)
policy_90           enum: NONE | ALERT_ONLY | REDUCE_OUTPUT
policy_100          enum: BLOCK | ALLOW_WITH_ALERT
created_at          datetime
updated_at          datetime
```

**`loop_detections` table**:

```
id                  UUID
customer_id         str
feature             str
tool_name           str
repeat_count        int
window_seconds      int
cost_before_stop    decimal
occurred_at         datetime
action_taken        enum: STOPPED | ALERTED_ONLY
```

**`telemetry_queue` table** — local buffer for failed uploads to the hosted dashboard:

```
id                  UUID
payload             JSONB          # the aggregated event, ready to send
attempts            int
last_attempt_at     datetime, nullable
created_at          datetime
```

### 3.2 Hosted dashboard (Django + Postgres, on your server)

**`Project`** — one per customer company using MarginGuard:

```
id                  UUID
name                str
api_key             str (hashed, shown once)
plan                enum: COMMUNITY | TEAM | GROWTH | SCALE
owner               FK User
stripe_customer_id  str, nullable
created_at          datetime
```

**`CostEvent`** — the aggregated telemetry received from a self-hosted proxy (mirrors the proxy's `requests` row, minus anything content-bearing — there never was any content, so this is a direct structural mirror):

```
id                  UUID
project             FK Project
customer_id         str            # the founder's end-customer, opaque string to us
feature             str
plan                str, nullable
provider            str
model               str
input_tokens        int
output_tokens       int
cost_usd            decimal
latency_ms          int
status              str
occurred_at         datetime
received_at         datetime
```

**`Alert`**:

```
id                  UUID
project             FK Project
type                enum: BUDGET_THRESHOLD | ANOMALY | LOOP_DETECTED
customer_id         str, nullable
message             text
severity            enum: INFO | WARNING | CRITICAL
acknowledged        bool
created_at          datetime
```

**`BenchmarkSnapshot`** — nightly aggregation across the whole install base, fully anonymised, used for the "your cost-per-summarisation vs similar products" feature:

```
id                  UUID
feature_category    str            # normalised feature label, e.g. "summarisation"
p50_cost_usd        decimal
p90_cost_usd        decimal
sample_size         int
computed_at         datetime
```

No `Project` or `customer_id` link on `BenchmarkSnapshot` — it is a global, anonymous rollup by design, and this must be enforced at the query level, not just by convention.

---

## 4. Architecture

### 4.1 System diagram

```
┌───────────────────────────────────────────────────────────────┐
│  CUSTOMER'S INFRASTRUCTURE (open source, self-hosted)         │
│                                                                 │
│  Their AI SaaS app                                             │
│        │                                                       │
│        │ openai.api_base = "http://marginguard:8000/v1"        │
│        ▼                                                       │
│  ┌─────────────────────────────────────────────┐               │
│  │  MarginGuard Proxy (FastAPI)                 │               │
│  │  ├─ auth passthrough (their OpenAI key)      │               │
│  │  ├─ cost predictor                           │               │
│  │  ├─ budget enforcer                          │               │
│  │  ├─ loop detector                            │               │
│  │  ├─ duplicate detector                       │               │
│  │  └─ local logger (SQLite/Postgres)           │               │
│  └───────────────┬───────────────────────────────┘              │
│                  │ pass-through request                         │
│                  ▼                                               │
│           OpenAI / Anthropic API (direct, never touches you)    │
│                  │                                                │
│                  │ (async, batched, best-effort, queued on fail) │
│                  ▼                                                │
└──────────────────┼────────────────────────────────────────────┘
                   │  HTTPS — aggregated numbers only, no content
                   ▼
┌───────────────────────────────────────────────────────────────┐
│  YOUR HOSTED SERVICE                                            │
│  ┌─────────────────┐    ┌──────────────────┐                   │
│  │ Ingestion API    │───▶│ PostgreSQL       │                   │
│  │ (DRF)            │    │ (CostEvent, etc) │                   │
│  └─────────────────┘    └────────┬─────────┘                   │
│                                   │                               │
│  ┌─────────────────┐    ┌────────▼─────────┐                   │
│  │ Celery + Redis   │───▶│ Anomaly detection │                  │
│  │ (nightly jobs)   │    │ Benchmarking      │                  │
│  └─────────────────┘    │ Alert generation  │                  │
│                          └────────┬──────────┘                  │
│                                   │                               │
│  ┌─────────────────┐    ┌────────▼─────────┐                   │
│  │ React Dashboard  │◀───│ Django REST API   │                  │
│  │ (charts, tables) │    │                   │                  │
│  └─────────────────┘    └───────────────────┘                  │
└───────────────────────────────────────────────────────────────┘
```

### 4.2 Critical design principle: fail open, never fail closed on the proxy

If the proxy's internal logic errors, or the hosted telemetry upload fails, **the underlying API request must still succeed**. The proxy's job is to observe and enforce configured budgets — it must never become a new point of failure for the customer's product beyond the budget rules they explicitly configured. Concretely:

- Telemetry upload failures are queued locally and retried; they never block or fail the proxied request
- If the cost-calculation logic throws an unexpected exception, log it, pass the request through unmodified, and alert (don't block)
- Only two things are allowed to actually block a request: (a) a configured hard budget being exceeded, per the founder's own policy, and (b) a detected agent loop, per the founder's own configured threshold — both are things the founder explicitly opted into

### 4.3 Repository structure

```
marginguard/
├── proxy/                          # THE OPEN SOURCE PACKAGE (separate repo or clear subfolder)
│   ├── pyproject.toml
│   ├── README.md                   # this is your marketing — write it carefully
│   ├── LICENSE                     # MIT or Apache 2.0
│   ├── docker-compose.yml          # one-command self-hosted deploy
│   ├── Dockerfile
│   ├── marginguard/
│   │   ├── __init__.py
│   │   ├── main.py                 # FastAPI app, route definitions
│   │   ├── config.py                # env-based config: budgets file path, telemetry on/off, hosted API key
│   │   ├── adapters/
│   │   │   ├── openai_adapter.py
│   │   │   └── anthropic_adapter.py
│   │   ├── core/
│   │   │   ├── cost_calculator.py   # token counting + pricing tables
│   │   │   ├── budget_enforcer.py
│   │   │   ├── loop_detector.py
│   │   │   └── duplicate_detector.py
│   │   ├── storage/
│   │   │   ├── models.py            # SQLAlchemy models for local storage
│   │   │   └── db.py
│   │   ├── telemetry/
│   │   │   ├── sender.py            # THIS FILE is the one to make maximally readable —
│   │   │   │                        # it is what a skeptical developer reads to verify trust
│   │   │   └── schema.py            # explicit allow-list of fields ever sent out
│   │   └── pricing/
│   │       └── rates.json           # per-model $/token, updated periodically
│   └── tests/
│       ├── test_cost_calculator.py
│       ├── test_budget_enforcer.py
│       ├── test_loop_detector.py
│       └── test_telemetry_schema.py  # asserts the allow-list can never include prompt/response content
│
├── dashboard/                       # THE HOSTED SAAS (private repo, or public — your call)
│   ├── backend/
│   │   ├── manage.py
│   │   ├── config/{settings,urls,celery}.py
│   │   └── apps/
│   │       ├── projects/            # Project, API key management
│   │       ├── ingestion/           # receives telemetry, writes CostEvent
│   │       ├── insights/            # anomaly detection, benchmarking
│   │       ├── alerts/              # alert rules + delivery (email/Slack)
│   │       └── billing/             # Stripe integration
│   └── frontend/
│       ├── package.json
│       └── src/
│           ├── pages/{Dashboard,Customers,Alerts,Settings,Billing}.tsx
│           ├── components/{MarginTable,CostTrendChart,AlertList}.tsx
│           └── api/client.ts
│
└── docs/
    ├── quickstart.md
    ├── self-hosting.md
    ├── telemetry-and-privacy.md      # the single most important doc page — explain exactly what leaves their infra
    └── DECISIONS.md
```

---

## 5. API Contracts

### 5.1 The proxy's public interface (OpenAI-compatible)

Founders change one line in their code:

```python
# before
client = OpenAI(api_key="sk-...")

# after
client = OpenAI(api_key="sk-...", base_url="http://localhost:8000/v1")
```

Metadata is passed via a custom header or an extra body field (OpenAI's SDK supports `extra_headers`):

```python
response = client.chat.completions.create(
    model="gpt-4o",
    messages=[...],
    extra_headers={
        "X-MarginGuard-Customer-Id": "user_481",
        "X-MarginGuard-Feature": "document_summary",
        "X-MarginGuard-Plan": "pro",
    },
)
```

If these headers are absent, the proxy still passes the request through and logs it under `customer_id=None, feature="unlabeled"` — it must never break an unlabelled request, only offer reduced insight on it.

### 5.2 Proxy local API (self-hosted, for the founder's own use)

```
GET  /internal/margins?period=30d
     → per-customer cost, revenue (if provided), margin %

GET  /internal/loops?period=7d
     → recent loop detections

GET  /internal/health
     → proxy status, queued telemetry count, DB connectivity
```

### 5.3 Hosted ingestion API

```
POST /api/ingest/events/
     Headers: Authorization: Bearer <project_api_key>
     Body: { "events": [ {CostEvent fields...}, ... ] }   # batched, up to 500 per call
     → 202 Accepted

GET  /api/dashboard/margins/?project=<id>&period=30d
GET  /api/dashboard/customers/<customer_id>/timeline/
GET  /api/dashboard/alerts/?project=<id>&acknowledged=false
POST /api/dashboard/alerts/<id>/acknowledge/
GET  /api/dashboard/benchmarks/?feature_category=summarisation
POST /api/billing/create-checkout-session/
POST /api/billing/webhook/          # Stripe webhook receiver
```

### 5.4 The telemetry allow-list (this is the trust contract — enforce it in code, not just docs)

```python
# telemetry/schema.py
ALLOWED_TELEMETRY_FIELDS = {
    "customer_id",      # opaque string, the founder's own ID scheme
    "feature",
    "plan",
    "provider",
    "model",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "latency_ms",
    "status",
    "occurred_at",
}
# Anything not in this set is dropped before the payload is constructed.
# There is a test (test_telemetry_schema.py) that asserts prompt/response
# fields can never appear here, even if someone edits this file carelessly later.
```

---

## 6. Detailed Phase-by-Phase Build Plan

Each phase below is written to be pasted directly into a Claude Code session as its own scoped task. Do not skip the "Review before continuing" checkpoints.

### Phase 0 — Repo setup & proxy skeleton (Week 1, ~6h)

**Goal:** a proxy that passes requests through to OpenAI unmodified, logs nothing yet, but proves the wiring works end to end.

Tasks for Claude Code:
- [ ] Initialise the `proxy/` repo structure exactly as in §4.3
- [ ] `pyproject.toml` with FastAPI, httpx, SQLAlchemy, pydantic, python-dotenv as dependencies
- [ ] `main.py`: a single route `POST /v1/chat/completions` that forwards the request body and headers (minus the `X-MarginGuard-*` custom ones) to `https://api.openai.com/v1/chat/completions`, streams the response back unmodified
- [ ] Basic `Dockerfile` and `docker-compose.yml` that runs the proxy on port 8000
- [ ] `.env.example` with `OPENAI_API_BASE`, `MARGINGUARD_TELEMETRY_ENABLED=false`, `MARGINGUARD_HOSTED_API_KEY=` (empty by default)
- [ ] One test: mock the OpenAI endpoint, confirm a request through the proxy returns the same response as a direct call, with acceptable added latency

**Review before continuing:** run it against your own real OpenAI key with a real request. Confirm the response is byte-for-byte what you'd get calling OpenAI directly, and measure the added latency.

### Phase 1 — Cost calculation & local logging (Week 2, ~8h)

**Goal:** every request through the proxy gets accurately costed and logged locally, with zero telemetry leaving the machine.

Tasks for Claude Code:
- [ ] `pricing/rates.json`: per-model $/1K input tokens, $/1K output tokens, for the current OpenAI and Anthropic model lineups
- [ ] `core/cost_calculator.py`: given model name + input/output token counts, return `cost_usd` as a `Decimal` (never float, for a money calculation)
- [ ] Extract token usage from the OpenAI response (`usage.prompt_tokens`, `usage.completion_tokens`) — for streaming responses, tally as chunks arrive
- [ ] `storage/models.py`: SQLAlchemy models for `requests`, matching §3.1
- [ ] Write every proxied request to the local DB after completion, including the `X-MarginGuard-*` metadata if present
- [ ] Unit tests for `cost_calculator.py` covering every model in `rates.json`, including edge cases (zero tokens, unknown model → graceful fallback with a warning, not a crash)

**Review before continuing:** manually verify 5 real requests' logged costs against OpenAI's own billing dashboard for the same calls — they must match to the cent, or the whole product's credibility is gone.

### Phase 2 — Budget enforcement (Week 3, ~8h)

**Goal:** founders can configure a hard budget per customer or feature, and the proxy actually blocks or alerts according to policy.

Tasks for Claude Code:
- [ ] `storage/models.py`: add `budgets` table per §3.1
- [ ] Config format: a simple YAML or JSON file the founder edits (`budgets.yaml`), loaded on startup and hot-reloadable on file change
- [ ] `core/budget_enforcer.py`: before forwarding a request, check current period spend for the relevant customer/feature against configured budget; apply the policy at 70/90/100% thresholds
- [ ] At 100% with policy `BLOCK`: return a clear error response (OpenAI-compatible error shape) rather than forwarding — the founder's app should get something it can catch and handle gracefully, not a generic 500
- [ ] Logging: every block event is written to `requests` with `status=BLOCKED_BUDGET`
- [ ] Unit tests: budget under/at/over threshold, per-customer vs per-feature vs global scope, policy application at each threshold

**Review before continuing:** manually trigger a budget block with a test customer and confirm the error response is something a real app could catch and show the end user gracefully (not a stack trace).

### Phase 3 — Loop & duplicate detection (Week 4, ~7h)

**Goal:** catch the single most dramatic failure mode — an agent looping and burning money with no progress.

Tasks for Claude Code:
- [ ] `core/loop_detector.py`: track tool calls per customer/feature in a sliding window (e.g. last 5 minutes); if the same tool name + argument hash repeats N times (configurable, default 4) with no new distinct arguments, flag as a loop
- [ ] `core/duplicate_detector.py`: hash the request body (messages + model); if an identical request from the same customer arrives within a short window (default 60s), flag as a likely duplicate/retry storm — log it, and optionally block per policy
- [ ] Loop detection triggers the same budget-enforcer blocking mechanism, with `status=BLOCKED_LOOP`
- [ ] `loop_detections` table per §3.1
- [ ] Unit tests: simulate a genuine loop (same tool, same args, 5 times), simulate legitimate repeated calls with *different* arguments (must NOT trigger), simulate a burst of identical requests (duplicate detection)

**Review before continuing:** this is the feature most likely to have false positives — deliberately test a legitimate use case that repeats a tool call with varying arguments and confirm it is never flagged.

### Phase 4 — Local dashboard endpoints & CLI polish (Week 5, ~6h)

**Goal:** the proxy is genuinely useful standalone, with zero hosted service required — this is what makes the open-source trust story real rather than a checkbox.

Tasks for Claude Code:
- [ ] `/internal/margins` endpoint: aggregate `requests` by customer, show total cost, request count, and (if the founder supplies a revenue figure per customer in config) margin %
- [ ] `/internal/loops` endpoint: recent loop detections
- [ ] `/internal/health` endpoint
- [ ] A minimal read-only HTML page (server-rendered, no build step needed) at `/internal/dashboard` showing the margins table — this is optional polish but meaningfully increases "wow, this just works" on first deploy
- [ ] CLI: `marginguard init` scaffolds a `budgets.yaml` and `.env` in the current directory with sensible defaults and comments

**Review before continuing:** deploy the proxy fresh from `docker compose up` on a clean machine/VM with no prior config, following only your own README, and time how long it takes to get a working request through it. Target under 10 minutes.

### Phase 5 — Telemetry sender (Week 6, ~7h)

**Goal:** the bridge to the hosted dashboard — the most trust-sensitive code in the whole project.

Tasks for Claude Code:
- [ ] `telemetry/schema.py`: the explicit allow-list per §5.4, plus a function that strictly constructs the outgoing payload from only those fields
- [ ] `test_telemetry_schema.py`: a test that asserts, by inspecting the actual `requests` DB row's full field set, that any field NOT in the allow-list is provably excluded from the constructed payload — this test should fail loudly if someone later adds a field to `requests` (e.g. a raw prompt for debugging) and forgets to explicitly exclude it
- [ ] `telemetry/sender.py`: batches events (up to 500), POSTs to the hosted ingestion API, on failure writes to the local `telemetry_queue` table and retries with exponential backoff
- [ ] Telemetry is **off by default** (`MARGINGUARD_TELEMETRY_ENABLED=false`); turning it on requires setting a hosted API key, obtained by signing up for the dashboard
- [ ] `docs/telemetry-and-privacy.md`: a plain-language page listing exactly what is and isn't sent, linking directly to `schema.py` in the repo as proof

**Review before continuing:** read `telemetry/sender.py` and `schema.py` yourself as if you were a skeptical developer evaluating whether to trust this. If anything is unclear or feels like it needs "trust me," rewrite it until it doesn't.

### Phase 6 — Hosted dashboard backend (Weeks 7–8, ~14h)

Tasks for Claude Code:
- [ ] Django project scaffold per §4.3 repo structure
- [ ] `apps/projects`: `Project` model, API key generation (hashed at rest, shown once on creation), regeneration endpoint
- [ ] `apps/ingestion`: `POST /api/ingest/events/` — validates the API key, writes `CostEvent` rows in bulk, returns 202 immediately (don't do heavy processing synchronously)
- [ ] `apps/insights`: Celery task, nightly — anomaly detection (a customer's daily cost significantly exceeds their own trailing 14-day average — start with a simple z-score or percentage-deviation rule before anything fancier) and benchmark snapshot computation
- [ ] `apps/alerts`: `Alert` model, rule evaluation (budget threshold crossed, anomaly detected, loop detected — the latter two ingested directly as event flags from the proxy's `status` field), email delivery via a transactional email provider (Postmark/Resend — pick one, both have generous free tiers)
- [ ] `apps/billing`: Stripe Checkout session creation, Customer Portal link, webhook handler updating `Project.plan` on subscription events
- [ ] DRF serializers and views for all dashboard read endpoints per §5.3
- [ ] Django admin registered for `Project`, `CostEvent`, `Alert` — your own debugging tool

**Review before continuing:** manually POST a batch of fake `CostEvent` payloads to the ingestion endpoint and confirm they appear correctly attributed in the admin panel, including that a project can only ever see its own data (test this explicitly — a data leak between projects here is the worst possible bug for this product).

### Phase 7 — Hosted dashboard frontend (Weeks 9–10, ~14h)

Tasks for Claude Code:
- [ ] Vite + React + TypeScript + Tailwind scaffold
- [ ] Auth: simple login against the Django backend (session or token)
- [ ] `Dashboard` page: margin table (customer, revenue if provided, cost, margin %, status colour) — this table is the entire value proposition, make it excellent before anything else
- [ ] `CostTrendChart`: per-customer or aggregate cost over time (Recharts line chart)
- [ ] `Alerts` page: list, filter by acknowledged/unacknowledged, acknowledge action
- [ ] `Settings` page: API key display/regeneration, budget config viewer (read-only mirror of the self-hosted `budgets.yaml` — v1 does not need to let them edit it remotely)
- [ ] `Billing` page: current plan, upgrade/downgrade via Stripe Customer Portal link
- [ ] Empty states: a project with zero events yet should show clear setup instructions (link to quickstart docs), not a blank table

**Review before continuing:** use the dashboard yourself with real data from your own proxy testing before showing it to anyone else.

### Phase 8 — Docs, packaging, and launch prep (Week 11, ~8h)

Tasks for Claude Code:
- [ ] `README.md` for the proxy repo — this is your single most important marketing asset. Structure: one-sentence value prop, a 30-second GIF/code snippet showing the one-line integration, "why this exists," quickstart, link to full docs
- [ ] `docs/quickstart.md`, `docs/self-hosting.md`, `docs/telemetry-and-privacy.md`
- [ ] GitHub Actions: lint (ruff), test (pytest), build and push Docker image on tag, publish to PyPI on tag
- [ ] Choose and add a licence (MIT recommended for maximum adoption)
- [ ] `CONTRIBUTING.md` — even a short one signals the project is alive
- [ ] Prepare a Show HN / Indie Hackers / relevant subreddit launch post — draft it, don't post yet

**Review before continuing:** have someone else (or yourself, a week later with fresh eyes) follow only the README from a clean environment and report every point of friction.

### Phase 9 — Launch & iterate (Week 12+, ongoing ~2–3h/week)

- [ ] Publish the repo, post in 2–3 relevant communities across a week (not all at once)
- [ ] Personally respond to every GitHub issue and comment within 24h for the first month — this matters disproportionately for early open-source trust
- [ ] Track the kill/pivot metrics from §1.4 weekly
- [ ] First 5 hosted signups: personally onboard them, ask directly what's missing before building anything new

---

## 7. Testing Strategy

| Area | Approach |
|---|---|
| Cost calculation | Exhaustive unit tests against `rates.json`; manual verification against real OpenAI billing for at least 10 real requests before any public release |
| Budget enforcement | Unit tests per scope (customer/feature/global) × per threshold (70/90/100) × per policy |
| Loop detection | Unit tests with both true positives (genuine loops) and deliberate false-positive traps (legitimate varying repeated calls) |
| Telemetry schema | A test that structurally guarantees the allow-list can't be silently bypassed by a future field addition |
| Multi-tenant isolation (hosted) | Explicit test: Project A's API key can never read Project B's `CostEvent` rows, under any endpoint |
| Fail-open behaviour | Chaos test: kill the local DB mid-request, kill network to the hosted API — confirm the proxied request still succeeds in both cases |

---

## 8. Pricing & Business Model (for reference while building)

| Tier | Price | Includes |
|---|---|---|
| Community | Free forever | Full self-hosted proxy, local-only analytics, no hosted dashboard |
| Team | €49/month | Hosted dashboard, 30-day history, email alerts, 3 seats |
| Growth | €149/month | 90-day history, benchmarking, anomaly detection, unlimited seats |
| Scale | €399/month | 1-year history, priority support, custom integrations |

Target: 4–5 Team-tier customers to reach the initial revenue goal, sourced from people who first discover and deploy the free open-source proxy.

---

## 9. Risk Register

| Risk | Mitigation |
|---|---|
| Nobody adopts the open-source proxy | Kill criterion in §1.4; positioning and launch channels matter as much as code |
| Cost calculations are wrong, damaging trust immediately | Manual verification against real provider billing before any public release, in every phase touching money |
| Telemetry sender leaks content despite the allow-list | Structural test in `test_telemetry_schema.py`, not just a docs promise |
| Proxy adds unacceptable latency | Async-first FastAPI design; measure from Phase 0 onward, not at the end |
| Loop detector false-positives, breaking legitimate agent workflows | Deliberate false-positive test cases from Phase 3 onward; conservative default thresholds |
| Multi-tenant data leak on the hosted side | Explicit isolation tests in Phase 6, treated as a launch blocker if failing |
| Scope creep into semantic caching / prompt compression / full observability | §1.2 non-goals are binding; these reintroduce exactly the trust and reliability problems this architecture was designed to avoid |
| Solo maintenance burden once open source gets traction | Budget 2h/week post-launch for issues/PRs; a slow but present maintainer beats a fast but silent one |

---

*Plan written 29 July 2026. Feed this to Claude Code one phase at a time, in order, reviewing the specified checkpoints before moving on.*
