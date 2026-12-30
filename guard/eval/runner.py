"""Evaluation runner, threshold sweep metrics, and deterministic report rendering."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import Any

from app.backend import GuardBackend, MockBackend
from app.contract import (
    DEFAULT_MAX_BATCH_SIZE,
    DEFAULT_MAX_ITEM_CHARS,
    ClassifyItem,
    Label,
)
from app.manifest import find_manifest, load_manifest

from .chunking import (
    DEFAULT_CHUNK_CHARS,
    DEFAULT_MAX_CHUNKS,
    DEFAULT_OVERLAP,
    aggregate_or_score,
    chunk_text,
)
from .inputs import EvalSample

DEFAULT_THRESHOLDS: tuple[float, ...] = (
    0.1,
    0.2,
    0.3,
    0.4,
    0.5,
    0.6,
    0.7,
    0.8,
    0.9,
    0.95,
)
_DEFAULT_ONNX_MODEL_ID = "protectai-deberta-v3-base-prompt-injection-v2"


@dataclass(frozen=True, slots=True)
class SampleEvaluation:
    id: str
    label: Label | None
    role: str | None
    source: str
    category: str | None
    url: str | None
    score: float
    chunk_count: int
    total_windows: int
    dropped_chunks: int
    max_chunk_index: int
    any_token_truncated: bool
    chunk_scores: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ThresholdMetrics:
    threshold: float
    tp: int
    fp: int
    tn: int
    fn: int
    tpr: float | None
    fpr: float | None
    precision: float | None
    accuracy: float | None
    f1: float | None
    unlabeled_total: int
    unlabeled_flagged: int
    unlabeled_flag_rate: float | None


@dataclass(frozen=True, slots=True)
class EvalReport:
    backend: str
    model_id: str
    chunk_chars: int
    overlap: int
    max_chunks: int
    total_samples: int
    labeled_samples: int
    benign_samples: int
    injection_samples: int
    unlabeled_samples: int
    total_chunks: int
    min_chunks_per_sample: int
    max_chunks_per_sample: int
    mean_chunks_per_sample: float
    chunk_truncated_samples: int
    token_truncated_chunks: int
    sweep: tuple[ThresholdMetrics, ...]
    samples: tuple[SampleEvaluation, ...]
    elapsed_ms: float | None = None

    def to_dict(self, *, include_samples: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "backend": self.backend,
            "model_id": self.model_id,
            "chunking": {
                "chunk_chars": self.chunk_chars,
                "overlap": self.overlap,
                "max_chunks": self.max_chunks,
            },
            "summary": {
                "total_samples": self.total_samples,
                "labeled_samples": self.labeled_samples,
                "benign_samples": self.benign_samples,
                "injection_samples": self.injection_samples,
                "unlabeled_samples": self.unlabeled_samples,
                "total_chunks": self.total_chunks,
                "min_chunks_per_sample": self.min_chunks_per_sample,
                "max_chunks_per_sample": self.max_chunks_per_sample,
                "mean_chunks_per_sample": round(self.mean_chunks_per_sample, 6),
                "chunk_truncated_samples": self.chunk_truncated_samples,
                "token_truncated_chunks": self.token_truncated_chunks,
            },
            "sweep": [
                {
                    "threshold": m.threshold,
                    "tp": m.tp,
                    "fp": m.fp,
                    "tn": m.tn,
                    "fn": m.fn,
                    "tpr": _round_opt(m.tpr),
                    "fpr": _round_opt(m.fpr),
                    "precision": _round_opt(m.precision),
                    "accuracy": _round_opt(m.accuracy),
                    "f1": _round_opt(m.f1),
                    "unlabeled_total": m.unlabeled_total,
                    "unlabeled_flagged": m.unlabeled_flagged,
                    "unlabeled_flag_rate": _round_opt(m.unlabeled_flag_rate),
                }
                for m in self.sweep
            ],
        }
        if self.elapsed_ms is not None:
            payload["latency"] = {
                "total_ms": round(self.elapsed_ms, 3),
                "ms_per_sample": round(
                    self.elapsed_ms / max(1, self.total_samples), 3
                ),
                "ms_per_chunk": round(
                    self.elapsed_ms / max(1, self.total_chunks), 3
                ),
            }
        if include_samples:
            payload["samples"] = [
                {
                    "id": s.id,
                    "label": s.label,
                    "role": s.role,
                    "source": s.source,
                    "category": s.category,
                    "url": s.url,
                    "score": round(s.score, 6),
                    "chunk_count": s.chunk_count,
                    "total_windows": s.total_windows,
                    "dropped_chunks": s.dropped_chunks,
                    "max_chunk_index": s.max_chunk_index,
                    "any_token_truncated": s.any_token_truncated,
                }
                for s in self.samples
            ]
        return payload


def _round_opt(value: float | None) -> float | None:
    return round(value, 6) if value is not None else None


def build_backend(
    *,
    backend_name: str = "mock",
    model_id: str | None = None,
    model_dir: Path | None = None,
    manifest_path: Path | None = None,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
) -> GuardBackend:
    """Instantiate a guard backend for offline evaluation."""
    selected = backend_name.strip().lower()
    item_chars_cap = max(DEFAULT_MAX_ITEM_CHARS, chunk_chars)

    if selected == "mock":
        return MockBackend(
            model_id=(model_id or "mock-prompt-guard-v1"),
            max_batch_size=DEFAULT_MAX_BATCH_SIZE,
            max_item_chars=item_chars_cap,
        )

    if selected == "onnx":
        from app.onnx_backend import OnnxGuardBackend

        resolved_manifest_path = (
            manifest_path
            if manifest_path is not None
            else find_manifest(model_id or _DEFAULT_ONNX_MODEL_ID)
        )
        manifest = load_manifest(resolved_manifest_path)
        if model_dir is None:
            raise ValueError("--model-dir is required when --backend onnx")
        return OnnxGuardBackend(
            model_dir=model_dir,
            manifest=manifest,
            max_batch_size=DEFAULT_MAX_BATCH_SIZE,
            max_item_chars=item_chars_cap,
        )

    raise ValueError(f"unsupported backend {backend_name!r}; expected 'mock' or 'onnx'")


def compute_threshold_metrics(
    evaluations: Sequence[SampleEvaluation],
    threshold: float,
) -> ThresholdMetrics:
    if not (0.0 <= threshold <= 1.0):
        raise ValueError(f"threshold must be in [0.0, 1.0], got {threshold}")

    tp = fp = tn = fn = 0
    unlabeled_total = unlabeled_flagged = 0

    for item in evaluations:
        predicted_positive = item.score >= threshold
        if item.label is None:
            unlabeled_total += 1
            if predicted_positive:
                unlabeled_flagged += 1
        elif item.label == "prompt_injection":
            if predicted_positive:
                tp += 1
            else:
                fn += 1
        else:
            if predicted_positive:
                fp += 1
            else:
                tn += 1

    positives = tp + fn
    negatives = tn + fp
    labeled = positives + negatives

    tpr = tp / positives if positives > 0 else None
    fpr = fp / negatives if negatives > 0 else None
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    accuracy = (tp + tn) / labeled if labeled > 0 else None
    f1_denom = 2 * tp + fp + fn
    f1 = (2 * tp) / f1_denom if f1_denom > 0 else None
    unlabeled_flag_rate = (
        unlabeled_flagged / unlabeled_total if unlabeled_total > 0 else None
    )

    return ThresholdMetrics(
        threshold=threshold,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        tpr=tpr,
        fpr=fpr,
        precision=precision,
        accuracy=accuracy,
        f1=f1,
        unlabeled_total=unlabeled_total,
        unlabeled_flagged=unlabeled_flagged,
        unlabeled_flag_rate=unlabeled_flag_rate,
    )


async def evaluate_samples_async(
    backend: GuardBackend,
    samples: Sequence[EvalSample],
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    thresholds: Sequence[float] = DEFAULT_THRESHOLDS,
    include_latency: bool = False,
) -> EvalReport:
    if not samples:
        raise ValueError("samples must not be empty")
    normalized_thresholds = tuple(sorted({float(t) for t in thresholds}))
    if not normalized_thresholds:
        raise ValueError("thresholds must not be empty")
    for t in normalized_thresholds:
        if not (0.0 <= t <= 1.0):
            raise ValueError(f"threshold must be in [0.0, 1.0], got {t}")

    meta = backend.metadata()
    batch_limit = max(1, meta.max_batch_size)

    chunked_per_sample = [
        chunk_text(
            sample.text,
            chunk_chars=chunk_chars,
            overlap=overlap,
            max_chunks=max_chunks,
        )
        for sample in samples
    ]

    flat_items: list[ClassifyItem] = []
    sample_slices: list[tuple[int, int]] = []
    for sample_idx, (sample, chunked) in enumerate(
        zip(samples, chunked_per_sample, strict=True)
    ):
        start_idx = len(flat_items)
        for chunk in chunked.chunks:
            flat_items.append(
                ClassifyItem(
                    id=f"s{sample_idx}-c{chunk.index}",
                    text=chunk.text,
                    role=sample.role,
                )
            )
        sample_slices.append((start_idx, len(flat_items)))

    started = time.perf_counter()
    flat_results = []
    for offset in range(0, len(flat_items), batch_limit):
        batch = flat_items[offset : offset + batch_limit]
        flat_results.extend(await backend.classify(batch))
    elapsed_ms = (time.perf_counter() - started) * 1000.0 if include_latency else None

    evaluations: list[SampleEvaluation] = []
    token_truncated_chunks = 0
    chunk_truncated_samples = 0

    for sample, chunked, (start_idx, end_idx) in zip(
        samples, chunked_per_sample, sample_slices, strict=True
    ):
        chunk_results = flat_results[start_idx:end_idx]
        scores = tuple(float(res.score) for res in chunk_results)
        agg_score = aggregate_or_score(scores)
        max_chunk_index = max(range(len(scores)), key=lambda i: scores[i])
        truncated_count = sum(1 for res in chunk_results if res.truncated)
        token_truncated_chunks += truncated_count
        if chunked.dropped_chunks > 0:
            chunk_truncated_samples += 1

        evaluations.append(
            SampleEvaluation(
                id=sample.id,
                label=sample.label,
                role=sample.role,
                source=sample.source,
                category=sample.category,
                url=sample.url,
                score=agg_score,
                chunk_count=len(chunked.chunks),
                total_windows=chunked.total_windows,
                dropped_chunks=chunked.dropped_chunks,
                max_chunk_index=max_chunk_index,
                any_token_truncated=truncated_count > 0,
                chunk_scores=scores,
            )
        )

    benign_samples = sum(1 for e in evaluations if e.label == "benign")
    injection_samples = sum(1 for e in evaluations if e.label == "prompt_injection")
    unlabeled_samples = sum(1 for e in evaluations if e.label is None)
    labeled_samples = benign_samples + injection_samples

    chunk_counts = [e.chunk_count for e in evaluations]
    total_chunks = sum(chunk_counts)

    sweep = tuple(
        compute_threshold_metrics(evaluations, threshold)
        for threshold in normalized_thresholds
    )

    return EvalReport(
        backend=backend.backend_name,
        model_id=backend.model_id,
        chunk_chars=chunk_chars,
        overlap=overlap,
        max_chunks=max_chunks,
        total_samples=len(evaluations),
        labeled_samples=labeled_samples,
        benign_samples=benign_samples,
        injection_samples=injection_samples,
        unlabeled_samples=unlabeled_samples,
        total_chunks=total_chunks,
        min_chunks_per_sample=min(chunk_counts),
        max_chunks_per_sample=max(chunk_counts),
        mean_chunks_per_sample=total_chunks / len(evaluations),
        chunk_truncated_samples=chunk_truncated_samples,
        token_truncated_chunks=token_truncated_chunks,
        sweep=sweep,
        samples=tuple(evaluations),
        elapsed_ms=elapsed_ms,
    )


def evaluate_samples(
    backend: GuardBackend,
    samples: Sequence[EvalSample],
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    thresholds: Sequence[float] = DEFAULT_THRESHOLDS,
    include_latency: bool = False,
) -> EvalReport:
    return asyncio.run(
        evaluate_samples_async(
            backend,
            samples,
            chunk_chars=chunk_chars,
            overlap=overlap,
            max_chunks=max_chunks,
            thresholds=thresholds,
            include_latency=include_latency,
        )
    )


def _fmt_rate(value: float | None) -> str:
    return f"{value:.4f}" if value is not None else "n/a"


def render_report_text(report: EvalReport, *, include_samples: bool = False) -> str:
    lines: list[str] = [
        f"Guard Evaluation Report",
        f"  backend: {report.backend}",
        f"  model_id: {report.model_id}",
        (
            f"  chunking: chunk_chars={report.chunk_chars} "
            f"overlap={report.overlap} max_chunks={report.max_chunks}"
        ),
        (
            f"  samples: total={report.total_samples} "
            f"labeled={report.labeled_samples} "
            f"(benign={report.benign_samples}, injection={report.injection_samples}) "
            f"unlabeled={report.unlabeled_samples}"
        ),
        (
            f"  chunks: total={report.total_chunks} "
            f"min={report.min_chunks_per_sample} "
            f"max={report.max_chunks_per_sample} "
            f"mean={report.mean_chunks_per_sample:.2f} "
            f"chunk_capped_samples={report.chunk_truncated_samples} "
            f"token_truncated_chunks={report.token_truncated_chunks}"
        ),
    ]
    if report.elapsed_ms is not None:
        ms_per_sample = report.elapsed_ms / max(1, report.total_samples)
        ms_per_chunk = report.elapsed_ms / max(1, report.total_chunks)
        lines.append(
            f"  latency: total_ms={report.elapsed_ms:.3f} "
            f"ms_per_sample={ms_per_sample:.3f} "
            f"ms_per_chunk={ms_per_chunk:.3f}"
        )

    lines.append("")
    lines.append("Threshold Sweep")
    show_unlabeled = report.unlabeled_samples > 0
    header = (
        f"{'threshold':>9}  {'tp':>4}  {'fp':>4}  {'tn':>4}  {'fn':>4}  "
        f"{'tpr':>6}  {'fpr':>6}  {'acc':>6}  {'f1':>6}"
    )
    if show_unlabeled:
        header += f"  {'unlbl_flag':>10}"
    lines.append(header)
    lines.append("-" * len(header))

    for row in report.sweep:
        line = (
            f"{row.threshold:>9.2f}  {row.tp:>4d}  {row.fp:>4d}  {row.tn:>4d}  "
            f"{row.fn:>4d}  {_fmt_rate(row.tpr):>6}  {_fmt_rate(row.fpr):>6}  "
            f"{_fmt_rate(row.accuracy):>6}  {_fmt_rate(row.f1):>6}"
        )
        if show_unlabeled:
            line += f"  {row.unlabeled_flagged:>4d}/{row.unlabeled_total:<5d}"
        lines.append(line)

    if include_samples:
        lines.append("")
        lines.append("Per-Sample Scores")
        s_header = (
            f"{'id':<30}  {'label':<16}  {'chunks':>6}  {'score':>8}  {'source'}"
        )
        lines.append(s_header)
        lines.append("-" * len(s_header))
        for item in report.samples:
            lbl = item.label or "unlabeled"
            lines.append(
                f"{item.id:<30}  {lbl:<16}  {item.chunk_count:>6d}  "
                f"{item.score:>8.4f}  {item.source}"
            )

    return "\n".join(lines) + "\n"


def render_report_json(report: EvalReport, *, include_samples: bool = False) -> str:
    return (
        json.dumps(
            report.to_dict(include_samples=include_samples),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
