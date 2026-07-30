import argparse
import sys
from pathlib import Path

_ENV_TEMPLATE = """\
# MarginGuard proxy configuration.
# Your OpenAI API key is never set here — it's passed through from your
# app's own Authorization header on each request, the same as calling
# OpenAI directly.
OPENAI_API_BASE=https://api.openai.com

# Hosted dashboard telemetry — off by default. See docs/telemetry-and-privacy.md.
MARGINGUARD_TELEMETRY_ENABLED=false
MARGINGUARD_HOSTED_API_KEY=
MARGINGUARD_HOSTED_API_BASE=https://api.marginguard.dev
MARGINGUARD_TELEMETRY_INTERVAL_SECONDS=30

# Founder-editable config files (all hot-reloaded, no restart needed).
MARGINGUARD_BUDGETS_FILE=budgets.yaml
MARGINGUARD_CUSTOMERS_FILE=customers.yaml
MARGINGUARD_OUTPUT_LIMITS_FILE=output_limits.yaml
MARGINGUARD_ROUTING_FILE=routing.yaml

# Agent loop detection: same tool + same arguments this many times in the
# window below gets the next request blocked.
MARGINGUARD_LOOP_THRESHOLD=4
MARGINGUARD_LOOP_WINDOW_SECONDS=300

# Duplicate/retry-storm detection: always logged; only blocks requests if
# you turn this on.
MARGINGUARD_DUPLICATE_WINDOW_SECONDS=60
MARGINGUARD_DUPLICATE_BLOCK_ENABLED=false
"""

_BUDGETS_TEMPLATE = """\
# MarginGuard budget configuration.
# Edit freely — this file is re-read automatically whenever it changes, no
# restart needed. Delete the example rule below and add your own.
#
# scope:      customer | feature | global
# period:     daily | monthly
# policy_70:  NONE | ALERT_ONLY | CHEAPER_MODEL (not yet implemented, falls back to an alert)
# policy_90:  NONE | ALERT_ONLY | REDUCE_OUTPUT (caps max_tokens on forwarded requests)
# policy_100: BLOCK | ALLOW_WITH_ALERT

budgets:
  - scope: global
    period: monthly
    max_cost_usd: 100.00
    policy_70: ALERT_ONLY
    policy_90: ALERT_ONLY
    policy_100: ALLOW_WITH_ALERT
"""


def _scaffold(path: Path, content: str) -> None:
    if path.exists():
        print(f"  {path.name} already exists, leaving it alone.")
        return
    path.write_text(content)
    print(f"  created {path.name}")


def cmd_init(_args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    print(f"Scaffolding MarginGuard config in {cwd}")
    _scaffold(cwd / ".env", _ENV_TEMPLATE)
    _scaffold(cwd / "budgets.yaml", _BUDGETS_TEMPLATE)
    print(
        "\nNext steps:\n"
        "  1. Review budgets.yaml and set real spend limits.\n"
        "  2. (Optional) create customers.yaml with per-customer revenue for margin % —\n"
        "     see customers.yaml.example in the repo.\n"
        "  3. (Optional) create output_limits.yaml and/or routing.yaml — see the\n"
        "     matching .example files in the repo.\n"
        "  4. docker compose up   (or: uvicorn marginguard.main:app)\n"
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="marginguard")
    subparsers = parser.add_subparsers(dest="command")

    init_parser = subparsers.add_parser("init", help="Scaffold budgets.yaml and .env in the current directory")
    init_parser.set_defaults(func=cmd_init)

    args = parser.parse_args()
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        sys.exit(1)
    sys.exit(func(args))


if __name__ == "__main__":
    main()
