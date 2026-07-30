import logging
import threading
from decimal import Decimal
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


class RevenueConfig:
    """Loads customers.yaml: optional monthly revenue per customer, used to
    compute margin % on /internal/margins. Entirely optional — a founder who
    never creates this file just gets cost/request-count numbers with no
    margin column, per §5.2. Hot-reloaded on file change, same as budgets.yaml.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._monthly_revenue: dict[str, Decimal] = {}
        self._load_if_changed(force=True)

    def _load_if_changed(self, force: bool = False) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except OSError:
            if force:
                logger.info("Customers file %s not found; no revenue configured.", self._path)
                self._monthly_revenue = {}
                self._mtime = None
            return

        if not force and mtime == self._mtime:
            return

        with self._lock:
            try:
                raw = self._path.read_text()
                data = yaml.safe_load(raw) or {}
                revenue = {
                    str(entry["customer_id"]): Decimal(str(entry["monthly_revenue_usd"]))
                    for entry in data.get("customers", [])
                    if entry.get("monthly_revenue_usd") is not None
                }
            except Exception:
                logger.exception(
                    "Failed to load customers file %s; keeping previously loaded data.", self._path
                )
                return
            self._monthly_revenue = revenue
            self._mtime = mtime

    def monthly_revenue_for(self, customer_id: str) -> Decimal | None:
        self._load_if_changed()
        return self._monthly_revenue.get(customer_id)
