"""Offline calibration and evaluation harness for seekwright-guard."""

from __future__ import annotations

from pathlib import Path
import sys

# Ensure guard/ is importable as `app.*` whether invoked as `python3 -m guard.eval`
# from repo root or `pytest` from guard/.
_GUARD_ROOT = Path(__file__).resolve().parent.parent
if str(_GUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(_GUARD_ROOT))

from .chunking import (  # noqa: E402
    DEFAULT_CHUNK_CHARS,
    DEFAULT_MAX_CHUNKS,
    DEFAULT_OVERLAP,
    Chunk,
    ChunkedText,
    aggregate_or_score,
    chunk_text,
)
from .inputs import (  # noqa: E402
    DEFAULT_FIXTURES_PATH,
    EvalSample,
    InputError,
    load_capture_records,
    load_fixtures,
)
from .runner import (  # noqa: E402
    DEFAULT_THRESHOLDS,
    EvalReport,
    SampleEvaluation,
    ThresholdMetrics,
    build_backend,
    evaluate_samples,
    render_report_json,
    render_report_text,
)

__all__ = [
    "Chunk",
    "ChunkedText",
    "DEFAULT_CHUNK_CHARS",
    "DEFAULT_FIXTURES_PATH",
    "DEFAULT_MAX_CHUNKS",
    "DEFAULT_OVERLAP",
    "DEFAULT_THRESHOLDS",
    "EvalReport",
    "EvalSample",
    "InputError",
    "SampleEvaluation",
    "ThresholdMetrics",
    "aggregate_or_score",
    "build_backend",
    "chunk_text",
    "evaluate_samples",
    "load_capture_records",
    "load_fixtures",
    "render_report_json",
    "render_report_text",
]
