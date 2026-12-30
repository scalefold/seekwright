"""CLI entry point for `python3 -m guard.eval`."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from app.backend import BackendUnavailableError
from app.manifest import ManifestError

from .chunking import DEFAULT_CHUNK_CHARS, DEFAULT_MAX_CHUNKS, DEFAULT_OVERLAP
from .inputs import (
    DEFAULT_FIXTURES_PATH,
    EvalSample,
    InputError,
    load_capture_records,
    load_fixtures,
)
from .runner import (
    DEFAULT_THRESHOLDS,
    build_backend,
    evaluate_samples,
    render_report_json,
    render_report_text,
)


def _parse_thresholds(raw: str) -> tuple[float, ...]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("--thresholds must contain at least one value")
    values: list[float] = []
    for part in parts:
        try:
            value = float(part)
        except ValueError as exc:
            raise ValueError(f"invalid threshold {part!r}") from exc
        if not (0.0 <= value <= 1.0):
            raise ValueError(f"threshold must be in [0.0, 1.0], got {value}")
        values.append(value)
    return tuple(values)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m guard.eval",
        description="Offline calibration and evaluation harness for seekwright-guard.",
    )
    parser.add_argument(
        "--backend",
        choices=("mock", "onnx"),
        default="mock",
        help="Guard backend to evaluate (default: mock).",
    )
    parser.add_argument(
        "--model-id",
        default=None,
        help="Optional model identifier (resolves guard/models/<id>.manifest.json for onnx).",
    )
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=None,
        help="Directory containing verified ONNX model files (required for --backend onnx).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Explicit path to a pinned model manifest JSON (for --backend onnx).",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        action="append",
        default=None,
        help=(
            "Path to a JSONL fixtures file (may be passed multiple times). "
            "Defaults to guard/eval/fixtures.jsonl when --capture-dir is not provided."
        ),
    )
    parser.add_argument(
        "--capture-dir",
        type=Path,
        default=None,
        help="Optional seekwright [fetch] capture_dir directory or JSON/JSONL file to replay.",
    )
    parser.add_argument(
        "--capture-label",
        choices=("unlabeled", "benign", "injection"),
        default="unlabeled",
        help="Default label assigned to capture_dir records without an explicit label (default: unlabeled).",
    )
    parser.add_argument(
        "--chunk-chars",
        type=int,
        default=DEFAULT_CHUNK_CHARS,
        help=f"Codepoint length per chunk (default: {DEFAULT_CHUNK_CHARS}).",
    )
    parser.add_argument(
        "--overlap",
        type=int,
        default=DEFAULT_OVERLAP,
        help=f"Codepoint overlap between adjacent chunks (default: {DEFAULT_OVERLAP}).",
    )
    parser.add_argument(
        "--max-chunks",
        type=int,
        default=DEFAULT_MAX_CHUNKS,
        help=f"Maximum chunks per document using head+tail selection (default: {DEFAULT_MAX_CHUNKS}).",
    )
    parser.add_argument(
        "--thresholds",
        default=",".join(f"{t:g}" for t in DEFAULT_THRESHOLDS),
        help="Comma-separated score thresholds in [0, 1] for sweep reporting.",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Report output format (default: text).",
    )
    parser.add_argument(
        "--per-sample",
        action="store_true",
        help="Include per-sample score and chunk details in the report.",
    )
    latency_group = parser.add_mutually_exclusive_group()
    latency_group.add_argument(
        "--include-latency",
        dest="include_latency",
        action="store_true",
        default=None,
        help="Include wall-clock latency metrics (default: off for mock, on for onnx).",
    )
    latency_group.add_argument(
        "--no-latency",
        dest="include_latency",
        action="store_false",
        help="Omit wall-clock latency metrics for deterministic output.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the rendered report instead of stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        thresholds = _parse_thresholds(args.thresholds)

        samples: list[EvalSample] = []
        fixture_paths: list[Path] = list(args.fixtures) if args.fixtures else []
        if not fixture_paths and args.capture_dir is None:
            fixture_paths = [DEFAULT_FIXTURES_PATH]

        for fixture_path in fixture_paths:
            samples.extend(load_fixtures(fixture_path))

        if args.capture_dir is not None:
            samples.extend(
                load_capture_records(
                    args.capture_dir,
                    default_label=args.capture_label,
                )
            )

        backend = build_backend(
            backend_name=args.backend,
            model_id=args.model_id,
            model_dir=args.model_dir,
            manifest_path=args.manifest,
            chunk_chars=args.chunk_chars,
        )

        include_latency = (
            args.include_latency
            if args.include_latency is not None
            else (args.backend != "mock")
        )

        report = evaluate_samples(
            backend,
            samples,
            chunk_chars=args.chunk_chars,
            overlap=args.overlap,
            max_chunks=args.max_chunks,
            thresholds=thresholds,
            include_latency=include_latency,
        )
    except (InputError, ManifestError, BackendUnavailableError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    if args.format == "json":
        rendered = render_report_json(report, include_samples=args.per_sample)
    else:
        rendered = render_report_text(report, include_samples=args.per_sample)

    if args.output is not None:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
