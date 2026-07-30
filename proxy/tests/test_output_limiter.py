import os
import time
from pathlib import Path

from marginguard.core.output_limiter import OutputLimiter


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "output_limits.yaml"
    path.write_text(text)
    return path


def test_no_file_means_no_limits(tmp_path):
    limiter = OutputLimiter(tmp_path / "does_not_exist.yaml")
    assert limiter.limit_for("chat_reply") is None


def test_configured_feature_returns_its_limit(tmp_path):
    path = _write(
        tmp_path,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    limiter = OutputLimiter(path)
    assert limiter.limit_for("chat_reply") == 300


def test_unconfigured_feature_returns_none():
    """False-positive guard: a feature with no entry must never be capped."""
    path_text = """
    output_limits:
      - feature: chat_reply
        max_output_tokens: 300
    """

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "output_limits.yaml"
        path.write_text(path_text)
        limiter = OutputLimiter(path)
        assert limiter.limit_for("document_summary") is None
        assert limiter.limit_for("unlabeled") is None


def test_multiple_features_are_independent(tmp_path):
    path = _write(
        tmp_path,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
          - feature: document_summary
            max_output_tokens: 800
        """,
    )
    limiter = OutputLimiter(path)
    assert limiter.limit_for("chat_reply") == 300
    assert limiter.limit_for("document_summary") == 800
    assert limiter.limit_for("something_else") is None


def test_hot_reload_picks_up_changes(tmp_path):
    path = _write(
        tmp_path,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    limiter = OutputLimiter(path)
    assert limiter.limit_for("chat_reply") == 300

    time.sleep(0.01)
    path.write_text(
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 50
        """
    )
    new_mtime = path.stat().st_mtime + 1
    os.utime(path, (new_mtime, new_mtime))

    assert limiter.limit_for("chat_reply") == 50


def test_malformed_file_keeps_previous_data_and_does_not_raise(tmp_path):
    path = _write(
        tmp_path,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    limiter = OutputLimiter(path)
    assert limiter.limit_for("chat_reply") == 300

    time.sleep(0.01)
    path.write_text("output_limits: [{feature: chat_reply, max_output_tokens: 10}")  # unclosed bracket
    new_mtime = path.stat().st_mtime + 1
    os.utime(path, (new_mtime, new_mtime))

    assert limiter.limit_for("chat_reply") == 300  # unchanged, no crash
