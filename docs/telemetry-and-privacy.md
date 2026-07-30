# Telemetry and privacy

This page exists so you don't have to take our word for any of it — every
claim below links to the actual code that enforces it.

## The short version

MarginGuard's proxy runs entirely on your own infrastructure. By default,
**nothing leaves your machine.** The only thing that ever calls out to a
MarginGuard-operated service is an optional, off-by-default sync to the
hosted dashboard, and even then it sends a small, fixed set of numbers —
never your prompts, your responses, or your customers' data.

## Is it on right now?

No, unless you explicitly set two environment variables:

```
MARGINGUARD_TELEMETRY_ENABLED=true
MARGINGUARD_HOSTED_API_KEY=<a key you got by signing up for the hosted dashboard>
```

If `MARGINGUARD_TELEMETRY_ENABLED` is unset, false, or `MARGINGUARD_HOSTED_API_KEY`
is empty, no telemetry code path ever runs — not "runs and sends nothing,"
but doesn't start at all. See the startup logic in
[`marginguard/main.py`](../proxy/marginguard/main.py): the background sender
task is only created inside the `if settings.marginguard_telemetry_enabled:`
branch, and only if a key is present.

## What gets sent, when it's on

Exactly these eleven fields, per proxied request, and nothing else:

| Field | Example | What it is |
|---|---|---|
| `customer_id` | `"user_481"` | Your own opaque ID for your customer — we never see who that actually is |
| `feature` | `"document_summary"` | Your own label for what the request was for |
| `plan` | `"pro"` | Your own label, if you set one |
| `provider` | `"OPENAI"` | Which LLM provider was called |
| `model` | `"gpt-4o-mini"` | Which model was called |
| `input_tokens` | `142` | Token count, not content |
| `output_tokens` | `38` | Token count, not content |
| `cost_usd` | `"0.00012"` | Computed cost for the request |
| `latency_ms` | `540` | How long the request took |
| `status` | `"OK"` | OK / blocked-by-budget / blocked-by-loop-detection / error |
| `occurred_at` | `"2026-07-30T00:19:32Z"` | Timestamp |

That's the entire list. It's defined in one place —
[`marginguard/telemetry/schema.py`](../proxy/marginguard/telemetry/schema.py)
— as `ALLOWED_TELEMETRY_FIELDS`.

## What never gets sent

- The content of any prompt or completion — we don't even parse it beyond
  extracting token counts
- Tool/function-call names or arguments (used locally for loop detection,
  never transmitted)
- Error response bodies (these can echo fragments of an upstream request and
  are deliberately excluded)
- Your OpenAI/Anthropic API key (it's forwarded straight through to the
  provider on every request and never stored or logged by MarginGuard at all)
- Your database's internal row IDs
- Anything not in the table above, full stop — including fields that don't
  exist yet. See "how this is actually enforced" below.

## How this is actually enforced, not just documented

The function that builds an outgoing event,
[`build_telemetry_payload`](../proxy/marginguard/telemetry/schema.py), does
not accept a row and strip out the bad parts. It does the opposite: it
starts from nothing and asks for exactly the eleven field names above, one
at a time, and never looks at anything else about the row it's given. A
field that isn't on that list isn't filtered out — it's never read in the
first place.

That means if a future version of MarginGuard adds a new column to the
local `requests` table (a raw prompt kept for debugging, say), it would
have to be *deliberately* added to `ALLOWED_TELEMETRY_FIELDS` to ever reach
this payload. Forgetting to update a blocklist can't cause a leak, because
there is no blocklist.

[`tests/test_telemetry_schema.py`](../proxy/tests/test_telemetry_schema.py)
proves this holds, including a test that simulates exactly that scenario —
a hypothetical future row with invented fields like `raw_prompt`,
`system_prompt`, and `customer_email` — and asserts none of them can reach
the payload, plus a test that instruments attribute access itself to prove
the code never even touches a disallowed field, not just that the output
happens to exclude it.

## What happens if the upload fails

If your machine can't reach the hosted dashboard, the event is written to a
local `telemetry_queue` table and retried later with exponential backoff
(30s, 60s, 120s, ... capped at 1 hour). Nothing is dropped, and — same rule
as everywhere else in the proxy — a telemetry failure can never affect or
block the actual request to OpenAI/Anthropic that it's describing. See
[`marginguard/telemetry/sender.py`](../proxy/marginguard/telemetry/sender.py).

## Turning it off again

Set `MARGINGUARD_TELEMETRY_ENABLED=false` (or remove it) and restart the
proxy. Nothing further is sent. Anything already in your local
`telemetry_queue` table just sits there unsent — delete the rows yourself if
you want, or leave them, they never expire on their own but also never
transmit while telemetry is off.
