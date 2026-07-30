import logging
import threading
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


class OutputLimiter:
    """Loads output_limits.yaml: optional max_output_tokens per feature.

    Entirely optional — a feature with no configured entry is never capped.
    Hot-reloaded on file change, same pattern as budgets.yaml.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._limits: dict[str, int] = {}
        self._load_if_changed(force=True)

    def _load_if_changed(self, force: bool = False) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except OSError:
            if force:
                logger.info("Output limits file %s not found; no output limits configured.", self._path)
                self._limits = {}
                self._mtime = None
            return

        if not force and mtime == self._mtime:
            return

        with self._lock:
            try:
                raw = self._path.read_text()
                data = yaml.safe_load(raw) or {}
                limits = {
                    str(entry["feature"]): int(entry["max_output_tokens"])
                    for entry in data.get("output_limits", [])
                    if entry.get("max_output_tokens") is not None
                }
            except Exception:
                logger.exception(
                    "Failed to load output limits file %s; keeping previously loaded data.", self._path
                )
                return
            self._limits = limits
            self._mtime = mtime

    def limit_for(self, feature: str) -> int | None:
        self._load_if_changed()
        return self._limits.get(feature)
