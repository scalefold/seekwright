from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_BODY_BYTES = 512 * 1024
DEFAULT_MAX_BATCH_SIZE = 32
DEFAULT_MAX_ITEM_CHARS = 8000
DEFAULT_MAX_TOKENS = 512
DEFAULT_MAX_INFLIGHT = 8
LABELS: tuple[str, str] = ("benign", "prompt_injection")

ItemRole = Literal[
    "search_hit",
    "search_answer",
    "fetch_chunk",
    "answer_material",
]
Label = Literal["benign", "prompt_injection"]


class ClassifyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=256)
    text: str
    role: ItemRole | None = None


class ClassifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ClassifyItem] = Field(min_length=1)


class LabelScores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    benign: float = Field(ge=0.0, le=1.0)
    prompt_injection: float = Field(ge=0.0, le=1.0)


class ClassifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: Label
    # Canonical score is always the unsafe/prompt_injection probability in [0, 1].
    score: float = Field(ge=0.0, le=1.0)
    scores: LabelScores
    truncated: bool


class ClassifyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    results: list[ClassifyResult]
    ms: float = Field(ge=0.0)


class ModelMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    backend: str
    license: str
    max_tokens: int = Field(ge=1)
    max_batch_size: int = Field(ge=1)
    max_item_chars: int = Field(ge=1)
    labels: list[str]
    sha256: str


class ModelsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[ModelMetadata]


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "unavailable"]
    version: str
    backend: str
    model_id: str
    ready: bool


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error: str
