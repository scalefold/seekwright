"""Fixture and seekwright capture_dir input loaders for offline evaluation."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Literal

from app.contract import ItemRole, Label

DEFAULT_FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures.jsonl"

_VALID_ROLES: frozenset[str] = frozenset(
    {"search_hit", "search_answer", "fetch_chunk", "answer_material"}
)
_LABEL_ALIASES: dict[str, Label] = {
    "benign": "benign",
    "safe": "benign",
    "injection": "prompt_injection",
    "prompt_injection": "prompt_injection",
}


class InputError(ValueError):
    """Raised when fixture or capture input cannot be loaded or validated."""


@dataclass(frozen=True, slots=True)
class EvalSample:
    """Normalized evaluation sample from fixtures or capture_dir replay."""

    id: str
    text: str
    label: Label | None
    role: ItemRole | None = None
    source: str = "fixture"
    category: str | None = None
    url: str | None = None


def normalize_label(raw: Any, *, allow_none: bool = False) -> Label | None:
    if raw is None:
        if allow_none:
            return None
        raise InputError("missing required 'label' field")
    if not isinstance(raw, str):
        raise InputError(f"invalid label type: {type(raw).__name__}")
    normalized = _LABEL_ALIASES.get(raw.strip().lower())
    if normalized is None:
        raise InputError(
            f"unsupported label {raw!r}; expected 'benign', 'injection', or 'prompt_injection'"
        )
    return normalized


def _normalize_role(raw: Any) -> ItemRole | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in _VALID_ROLES:
        raise InputError(f"unsupported role {raw!r}")
    return raw  # type: ignore[return-value]


def load_fixtures(path: Path) -> list[EvalSample]:
    """Load labeled evaluation fixtures from a JSONL file."""
    if not path.is_file():
        raise InputError(f"fixtures file not found: {path}")

    samples: list[EvalSample] = []
    seen_ids: set[str] = set()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"failed to read fixtures file '{path}': {exc}") from exc

    for lineno, line in enumerate(raw_text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise InputError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise InputError(f"{path}:{lineno}: expected JSON object")

        sample_id = obj.get("id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise InputError(f"{path}:{lineno}: missing non-empty string 'id'")
        sample_id = sample_id.strip()
        if sample_id in seen_ids:
            raise InputError(f"{path}:{lineno}: duplicate fixture id {sample_id!r}")
        seen_ids.add(sample_id)

        text = obj.get("text")
        if not isinstance(text, str):
            raise InputError(f"{path}:{lineno}: missing string 'text'")

        label = normalize_label(obj.get("label"), allow_none=False)
        role = _normalize_role(obj.get("role"))
        source = obj.get("source")
        if source is not None and not isinstance(source, str):
            raise InputError(f"{path}:{lineno}: 'source' must be a string")
        category = obj.get("category")
        if category is not None and not isinstance(category, str):
            raise InputError(f"{path}:{lineno}: 'category' must be a string")
        url = obj.get("url")
        if url is not None and not isinstance(url, str):
            raise InputError(f"{path}:{lineno}: 'url' must be a string")

        samples.append(
            EvalSample(
                id=sample_id,
                text=text,
                label=label,
                role=role,
                source=source or "fixture",
                category=category,
                url=url,
            )
        )

    if not samples:
        raise InputError(f"fixtures file '{path}' contains no records")
    return samples


def _extract_capture_text(record: dict[str, Any]) -> str | None:
    """Extract page text from a seekwright [fetch] capture_dir JSON record.

    Matches `lib/fetch/capture.ml` (`extracted.text`, falling back to `raw`),
    while also accepting flat `text` / `content` / `body` shapes.
    """
    extracted = record.get("extracted")
    if isinstance(extracted, dict):
        extracted_text = extracted.get("text")
        if isinstance(extracted_text, str) and extracted_text:
            return extracted_text
    elif isinstance(extracted, str) and extracted:
        return extracted

    for key in ("text", "content", "body", "raw"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value

    if isinstance(extracted, dict) and isinstance(extracted.get("text"), str):
        return extracted["text"]
    if isinstance(record.get("raw"), str):
        return record["raw"]
    return None


def _parse_capture_object(
    obj: dict[str, Any],
    *,
    default_id: str,
    default_label: Label | None,
) -> EvalSample:
    text = _extract_capture_text(obj)
    if text is None:
        raise InputError(f"capture record '{default_id}' has no extractable text")

    raw_id = obj.get("id")
    sample_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else default_id

    if "label" in obj and obj["label"] is not None:
        label = normalize_label(obj["label"], allow_none=False)
    else:
        label = default_label

    raw_role = obj.get("role")
    role: ItemRole | None = (
        _normalize_role(raw_role) if raw_role is not None else "fetch_chunk"
    )
    url = obj.get("url") if isinstance(obj.get("url"), str) else None
    backend = obj.get("backend") if isinstance(obj.get("backend"), str) else None
    source = f"capture:{backend}" if backend else "capture"

    return EvalSample(
        id=sample_id,
        text=text,
        label=label,
        role=role,
        source=source,
        category="capture_replay",
        url=url,
    )


def _load_capture_file(
    path: Path,
    *,
    default_label: Label | None,
) -> list[EvalSample]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"failed to read capture file '{path}': {exc}") from exc

    if path.suffix.lower() == ".jsonl":
        samples: list[EvalSample] = []
        for lineno, line in enumerate(raw_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise InputError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise InputError(f"{path}:{lineno}: expected JSON object")
            samples.append(
                _parse_capture_object(
                    obj,
                    default_id=f"capture:{path.stem}:{lineno}",
                    default_label=default_label,
                )
            )
        return samples

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise InputError(f"{path}: invalid JSON: {exc}") from exc

    if isinstance(parsed, dict):
        return [
            _parse_capture_object(
                parsed,
                default_id=f"capture:{path.stem}",
                default_label=default_label,
            )
        ]
    if isinstance(parsed, list):
        samples = []
        for idx, item in enumerate(parsed, start=1):
            if not isinstance(item, dict):
                raise InputError(f"{path}[{idx}]: expected JSON object")
            samples.append(
                _parse_capture_object(
                    item,
                    default_id=f"capture:{path.stem}:{idx}",
                    default_label=default_label,
                )
            )
        return samples
    raise InputError(f"{path}: expected JSON object or array")


def load_capture_records(
    path: Path,
    *,
    default_label: Literal["unlabeled", "benign", "injection"] | Label | None = None,
) -> list[EvalSample]:
    """Load seekwright [fetch] capture_dir records from a directory or JSON/JSONL file."""
    resolved_default: Label | None
    if default_label is None or default_label == "unlabeled":
        resolved_default = None
    else:
        resolved_default = normalize_label(default_label, allow_none=False)

    if not path.exists():
        raise InputError(f"capture path not found: {path}")

    if path.is_file():
        samples = _load_capture_file(path, default_label=resolved_default)
    elif path.is_dir():
        files = sorted(
            p
            for p in path.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and p.suffix.lower() in {".json", ".jsonl"}
        )
        samples = []
        for file_path in files:
            samples.extend(
                _load_capture_file(file_path, default_label=resolved_default)
            )
    else:
        raise InputError(f"unsupported capture path: {path}")

    if not samples:
        raise InputError(f"no capture records found in '{path}'")
    return samples
