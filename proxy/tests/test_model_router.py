import os
import time
from pathlib import Path

from marginguard.core.model_router import ModelRouter


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "routing.yaml"
    path.write_text(text)
    return path


def test_no_file_means_no_routes(tmp_path):
    router = ModelRouter(tmp_path / "does_not_exist.yaml")
    assert router.route_for("chat_reply") is None


def test_configured_feature_returns_its_route(tmp_path):
    path = _write(
        tmp_path,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    router = ModelRouter(path)
    assert router.route_for("document_summary") == "gpt-4o-mini"


def test_unconfigured_feature_returns_none(tmp_path):
    """False-positive guard: a feature with no entry must never be routed."""
    path = _write(
        tmp_path,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    router = ModelRouter(path)
    assert router.route_for("chat_reply") is None
    assert router.route_for("unlabeled") is None


def test_multiple_features_are_independent(tmp_path):
    path = _write(
        tmp_path,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
          - feature: chat_reply
            model: gpt-4o
        """,
    )
    router = ModelRouter(path)
    assert router.route_for("document_summary") == "gpt-4o-mini"
    assert router.route_for("chat_reply") == "gpt-4o"
    assert router.route_for("something_else") is None


def test_hot_reload_picks_up_changes(tmp_path):
    path = _write(
        tmp_path,
        """
        routing:
          - feature: chat_reply
            model: gpt-4o
        """,
    )
    router = ModelRouter(path)
    assert router.route_for("chat_reply") == "gpt-4o"

    time.sleep(0.01)
    path.write_text(
        """
        routing:
          - feature: chat_reply
            model: gpt-4o-mini
        """
    )
    new_mtime = path.stat().st_mtime + 1
    os.utime(path, (new_mtime, new_mtime))

    assert router.route_for("chat_reply") == "gpt-4o-mini"


def test_malformed_file_keeps_previous_data_and_does_not_raise(tmp_path):
    path = _write(
        tmp_path,
        """
        routing:
          - feature: chat_reply
            model: gpt-4o
        """,
    )
    router = ModelRouter(path)
    assert router.route_for("chat_reply") == "gpt-4o"

    time.sleep(0.01)
    path.write_text("routing: [{feature: chat_reply, model: gpt-4o-mini}")  # unclosed bracket
    new_mtime = path.stat().st_mtime + 1
    os.utime(path, (new_mtime, new_mtime))

    assert router.route_for("chat_reply") == "gpt-4o"  # unchanged, no crash
