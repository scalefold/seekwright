from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path, PurePosixPath
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .contract import DEFAULT_MAX_TOKENS, LABELS, Label

_REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_HF_REPO_RE = re.compile(r"^[^/\s]+/[^/\s]+$")
_HASH_CHUNK_BYTES = 1024 * 1024
_DEFAULT_MANIFESTS_DIR = Path(__file__).resolve().parent.parent / "models"


class ManifestError(Exception):
    """Raised when a model manifest or local model directory fails validation."""


def _validate_safe_relpath(raw: str, field_name: str) -> str:
    value = raw.strip()
    if not value or "\\" in value:
        raise ValueError(f"{field_name} must be a non-empty POSIX relative path")
    posix = PurePosixPath(value)
    if posix.is_absolute() or ".." in posix.parts or "." in posix.parts:
        raise ValueError(f"{field_name} must not traverse directories or be absolute")
    return posix.as_posix()


class ManifestFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    hf_path: str | None = None
    sha256: str = Field(min_length=1)
    size_bytes: int | None = Field(default=None, ge=1)
    source: Literal["huggingface", "local_export"] = "huggingface"

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return _validate_safe_relpath(value, "path")

    @field_validator("hf_path")
    @classmethod
    def _check_hf_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_safe_relpath(value, "hf_path")

    @property
    def remote_path(self) -> str:
        return self.hf_path if self.hf_path is not None else self.path

    @property
    def is_pinned_sha256(self) -> bool:
        return bool(_SHA256_RE.fullmatch(self.sha256)) and self.sha256 != ("0" * 64)


class ModelManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    id: str
    hf_repo: str
    hf_revision: str
    license: str = Field(min_length=1)
    license_url: str | None = None
    gated: bool = False
    attribution: str = Field(min_length=1)
    notice: str | None = None
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1, le=8192)
    model_file: str = "model.onnx"
    tokenizer_file: str = "tokenizer.json"
    label_map: dict[str, Label]
    files: list[ManifestFile] = Field(min_length=1)
    notes: str | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not _MODEL_ID_RE.fullmatch(value):
            raise ValueError("id must be a lowercase slug without path separators")
        return value

    @field_validator("hf_repo")
    @classmethod
    def _check_hf_repo(cls, value: str) -> str:
        if not _HF_REPO_RE.fullmatch(value):
            raise ValueError("hf_repo must have the form '<org>/<repo>'")
        return value

    @field_validator("hf_revision")
    @classmethod
    def _check_hf_revision(cls, value: str) -> str:
        # Reject branch/tag refs like 'main'; require a 40-char immutable commit SHA.
        if not _REVISION_RE.fullmatch(value):
            raise ValueError("hf_revision must be a pinned 40-character lowercase hex commit SHA")
        return value

    @field_validator("model_file", "tokenizer_file")
    @classmethod
    def _check_artifact_names(cls, value: str) -> str:
        return _validate_safe_relpath(value, "artifact path")

    @model_validator(mode="after")
    def _check_cross_fields(self) -> ModelManifest:
        n_classes = len(self.label_map)
        if n_classes < 2:
            raise ValueError("label_map must define at least two class indices")
        expected_keys = {str(i) for i in range(n_classes)}
        if set(self.label_map.keys()) != expected_keys:
            raise ValueError("label_map keys must be contiguous decimal indices starting at '0'")
        mapped_labels = set(self.label_map.values())
        if not set(LABELS).issubset(mapped_labels):
            raise ValueError("label_map must map at least one class to each canonical label")

        seen_paths: set[str] = set()
        for entry in self.files:
            if entry.path in seen_paths:
                raise ValueError(f"duplicate file entry in manifest: {entry.path}")
            seen_paths.add(entry.path)

        if self.model_file not in seen_paths:
            raise ValueError(f"manifest files must include model_file '{self.model_file}'")
        if self.tokenizer_file not in seen_paths:
            raise ValueError(
                f"manifest files must include tokenizer_file '{self.tokenizer_file}'"
            )
        return self

    def file_entry(self, relpath: str) -> ManifestFile:
        for entry in self.files:
            if entry.path == relpath:
                return entry
        raise ManifestError(f"manifest does not declare file '{relpath}'")


def default_manifests_dir() -> Path:
    if _DEFAULT_MANIFESTS_DIR.is_dir():
        return _DEFAULT_MANIFESTS_DIR
    for fallback in (Path.cwd() / "models", Path("/srv/guard/models")):
        if fallback.is_dir():
            return fallback
    return _DEFAULT_MANIFESTS_DIR


def find_manifest(model_id: str, manifests_dir: Path | None = None) -> Path:
    if not _MODEL_ID_RE.fullmatch(model_id):
        raise ManifestError("invalid model_id")
    base = manifests_dir if manifests_dir is not None else default_manifests_dir()
    candidate = (base / f"{model_id}.manifest.json").resolve()
    if candidate.parent != base.resolve():
        raise ManifestError("manifest path escapes manifests directory")
    if not candidate.is_file():
        raise ManifestError(f"manifest not found for model '{model_id}'")
    return candidate


def load_manifest(path: Path) -> ModelManifest:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"failed to read manifest '{path.name}': {exc}") from exc
    try:
        return ModelManifest.model_validate(raw)
    except ValidationError as exc:
        raise ManifestError(f"invalid manifest schema in '{path.name}': {exc}") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def ensure_manifest_pinned(manifest: ModelManifest) -> None:
    unpinned = [entry.path for entry in manifest.files if not entry.is_pinned_sha256]
    if unpinned:
        joined = ", ".join(unpinned)
        raise ManifestError(
            f"manifest '{manifest.id}' has unpinned sha256 checksums for: {joined}; "
            "populate exact 64-hex SHA-256 digests before loading or verifying"
        )


def verify_model_dir(model_dir: Path, manifest: ModelManifest) -> str:
    ensure_manifest_pinned(manifest)

    if not model_dir.is_dir():
        raise ManifestError(f"model directory does not exist: {model_dir}")

    root = model_dir.resolve()
    verified_digests: dict[str, str] = {}

    for entry in manifest.files:
        target = (root / entry.path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ManifestError(f"manifest file escapes model directory: {entry.path}") from exc

        if not target.is_file():
            raise ManifestError(f"missing required model file: {entry.path}")

        if entry.size_bytes is not None:
            actual_size = target.stat().st_size
            if actual_size != entry.size_bytes:
                raise ManifestError(
                    f"size mismatch for '{entry.path}': expected {entry.size_bytes}, got {actual_size}"
                )

        actual_sha = sha256_file(target)
        if not hmac.compare_digest(actual_sha, entry.sha256):
            raise ManifestError(f"sha256 mismatch for '{entry.path}'")
        verified_digests[entry.path] = actual_sha

    return verified_digests[manifest.model_file]
