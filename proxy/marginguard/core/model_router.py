import logging
import threading
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


class ModelRouter:
    """Loads routing.yaml: optional model override per feature.

    A feature with no configured rule is forwarded with whatever model the
    caller requested, unchanged. Hot-reloaded on file change, same pattern
    as budgets.yaml.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._routes: dict[str, str] = {}
        self._load_if_changed(force=True)

    def _load_if_changed(self, force: bool = False) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except OSError:
            if force:
                logger.info("Routing file %s not found; no model routing configured.", self._path)
                self._routes = {}
                self._mtime = None
            return

        if not force and mtime == self._mtime:
            return

        with self._lock:
            try:
                raw = self._path.read_text()
                data = yaml.safe_load(raw) or {}
                routes = {
                    str(entry["feature"]): str(entry["model"])
                    for entry in data.get("routing", [])
                    if entry.get("model")
                }
            except Exception:
                logger.exception("Failed to load routing file %s; keeping previously loaded data.", self._path)
                return
            self._routes = routes
            self._mtime = mtime

    def route_for(self, feature: str) -> str | None:
        self._load_if_changed()
        return self._routes.get(feature)
