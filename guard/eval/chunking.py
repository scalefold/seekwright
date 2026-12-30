"""Seekwright-compatible codepoint chunking and conservative OR aggregation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_CHUNK_CHARS = 1600
DEFAULT_OVERLAP = 200
DEFAULT_MAX_CHUNKS = 32


@dataclass(frozen=True, slots=True)
class Chunk:
    """One codepoint-indexed slice of an input document."""

    index: int
    start: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class ChunkedText:
    """Result of splitting a document with head+tail chunk capping."""

    chunks: tuple[Chunk, ...]
    total_windows: int
    dropped_chunks: int


def chunk_text(
    text: str,
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
) -> ChunkedText:
    """Split text into overlapping codepoint windows with head+tail capping.

    Matches the guard/core chunking spec (default 1600/200/32):
    - Indices are Unicode codepoint offsets (`str` indices in Python).
    - When total windows exceed `max_chunks`, keeps the head and tail windows
      (`ceil(max_chunks / 2)` head + `floor(max_chunks / 2)` tail) in document order.
    """
    if chunk_chars < 1:
        raise ValueError("chunk_chars must be >= 1")
    if overlap < 0:
        raise ValueError("overlap must be >= 0")
    if overlap >= chunk_chars:
        raise ValueError("overlap must be < chunk_chars")
    if max_chunks < 1:
        raise ValueError("max_chunks must be >= 1")

    length = len(text)
    if length <= chunk_chars:
        return ChunkedText(
            chunks=(Chunk(index=0, start=0, end=length, text=text),),
            total_windows=1,
            dropped_chunks=0,
        )

    step = chunk_chars - overlap
    windows: list[tuple[int, int]] = []
    start = 0
    while start < length:
        end = min(start + chunk_chars, length)
        windows.append((start, end))
        if end >= length:
            break
        start += step

    total_windows = len(windows)
    if total_windows > max_chunks:
        head_count = (max_chunks + 1) // 2
        tail_count = max_chunks - head_count
        selected = windows[:head_count] + (
            windows[-tail_count:] if tail_count > 0 else []
        )
        dropped = total_windows - max_chunks
    else:
        selected = windows
        dropped = 0

    chunks = tuple(
        Chunk(index=idx, start=s, end=e, text=text[s:e])
        for idx, (s, e) in enumerate(selected)
    )
    return ChunkedText(
        chunks=chunks,
        total_windows=total_windows,
        dropped_chunks=dropped,
    )


def aggregate_or_score(chunk_scores: Sequence[float]) -> float:
    """Conservative OR aggregation across chunk prompt-injection scores.

    Under any threshold `t`, flagging if any chunk satisfies `score >= t` is
    equivalent to `max(chunk_scores) >= t`.
    """
    if not chunk_scores:
        return 0.0
    score = max(chunk_scores)
    return min(1.0, max(0.0, float(score)))
