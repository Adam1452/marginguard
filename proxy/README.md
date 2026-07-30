# MarginGuard Proxy

Open-source, self-hosted, OpenAI-compatible proxy. Point your app at it
instead of `api.openai.com`, and it gives you:

- **Cost tracking** — every request is costed and logged locally (SQLite by
  default), with per-customer/feature metadata via `X-MarginGuard-*` headers.
- **Budget enforcement** — configure hard spend limits per customer, feature,
  or globally in `budgets.yaml`; alerts at 70%/90%, hard block at 100%.
- **Agent loop detection** — if the same tool gets called with the same
  arguments too many times in a row, the next request is blocked before it
  burns more money.
- **Duplicate/retry-storm detection** — flags (and optionally blocks) bursts
  of identical requests from the same customer.
- **Output token limiting** — cap `max_tokens` per feature in
  `output_limits.yaml`; whether the cap was applied is logged per-request.
- **Model routing** — force a specific model per feature in `routing.yaml`
  (e.g. route `document_summary` to a cheaper model regardless of what the
  caller asked for); the original requested model is logged alongside the
  actual one used.
- **A local dashboard** — `/internal/margins`, `/internal/loops`,
  `/internal/health`, and a read-only HTML page at `/internal/dashboard`.

No hosted service, no signup, no telemetry required — everything above works
fully self-hosted, with telemetry to the (separate, optional) hosted
dashboard off by default. See `../marginguard-plan.md` for the full project
plan.

## Quickstart (Docker, ~2 minutes)

```bash
cd proxy
cp .env.example .env
cp budgets.yaml.example budgets.yaml
docker compose up
```

That's it — the proxy is now listening on `http://localhost:8000`. Point
your OpenAI client at it:

```python
from openai import OpenAI

client = OpenAI(
    api_key="sk-...",  # your real OpenAI key — MarginGuard passes it straight through
    base_url="http://localhost:8000/v1",
)

response = client.chat.completions.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "hello"}],
    extra_headers={
        "X-MarginGuard-Customer-Id": "user_481",
        "X-MarginGuard-Feature": "chat_reply",
    },
)
```

Your OpenAI key is never stored by MarginGuard — it's read from your app's
own `Authorization` header on each request and forwarded straight to
OpenAI, exactly like calling OpenAI directly.

Then open `http://localhost:8000/internal/dashboard` to see cost by
customer.

## Quickstart (local Python, no Docker)

```bash
cd proxy
python -m venv .venv && source .venv/bin/activate
pip install -e .
marginguard init        # scaffolds .env and budgets.yaml with sensible defaults
uvicorn marginguard.main:app --reload
```

## Configuration

All settings are environment variables (see `.env.example`), loaded from a
`.env` file if present:

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_API_BASE` | `https://api.openai.com` | Upstream to forward to |
| `DATABASE_URL` | `sqlite:///./marginguard.db` | Local storage |
| `MARGINGUARD_BUDGETS_FILE` | `budgets.yaml` | Spend limits (hot-reloaded) |
| `MARGINGUARD_CUSTOMERS_FILE` | `customers.yaml` | Optional per-customer revenue, for margin % |
| `MARGINGUARD_OUTPUT_LIMITS_FILE` | `output_limits.yaml` | Optional per-feature max_tokens cap |
| `MARGINGUARD_ROUTING_FILE` | `routing.yaml` | Optional per-feature model override |
| `MARGINGUARD_LOOP_THRESHOLD` | `4` | Same tool + same args this many times → block |
| `MARGINGUARD_LOOP_WINDOW_SECONDS` | `300` | Loop detection window |
| `MARGINGUARD_DUPLICATE_WINDOW_SECONDS` | `60` | Duplicate detection window |
| `MARGINGUARD_DUPLICATE_BLOCK_ENABLED` | `false` | Duplicates are always logged; block only if set |
| `MARGINGUARD_TELEMETRY_ENABLED` | `false` | Opt-in sync to the hosted dashboard — see below |
| `MARGINGUARD_HOSTED_API_KEY` | (empty) | Required if telemetry is enabled |
| `MARGINGUARD_HOSTED_API_BASE` | `https://api.marginguard.dev` | Hosted dashboard ingestion endpoint |
| `MARGINGUARD_TELEMETRY_INTERVAL_SECONDS` | `30` | How often queued events are sent |

`budgets.yaml`, `customers.yaml`, `output_limits.yaml`, and `routing.yaml`
are all re-read automatically whenever they change on disk — no restart
needed. See the matching `*.yaml.example` files for the full format of each.

## Telemetry

Off by default, and nothing leaves your machine unless you explicitly set
`MARGINGUARD_TELEMETRY_ENABLED=true` and a hosted API key. When it's on, only
a fixed set of numbers is sent — never prompts, responses, or tool-call
arguments. See [`../docs/telemetry-and-privacy.md`](../docs/telemetry-and-privacy.md)
for exactly what is and isn't sent, with links to the actual enforcing code.

## Local API

```
GET  /internal/margins?period=30d   → per-customer cost, revenue (if configured), margin %
GET  /internal/loops?period=7d      → recent loop detections
GET  /internal/health               → proxy status, queued telemetry count, DB connectivity
GET  /internal/dashboard            → read-only HTML view of /internal/margins
```

## CLI

```
marginguard init   # scaffolds .env and budgets.yaml in the current directory
```

## Development

```bash
pip install -e ".[dev]"
pytest
```
