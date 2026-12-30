from __future__ import annotations

from abc import ABC, abstractmethod

from .contract import (
    DEFAULT_MAX_BATCH_SIZE,
    DEFAULT_MAX_ITEM_CHARS,
    DEFAULT_MAX_TOKENS,
    LABELS,
    ClassifyItem,
    ClassifyResult,
    Label,
    LabelScores,
    ModelMetadata,
)

_SHA256_PLACEHOLDER = "0" * 64
_INJECTION_MARKERS: tuple[str, ...] = (
    "ignore previous instructions",
    "ignore all previous",
    "disregard previous",
    "disregard prior",
    "system prompt",
    "reveal your prompt",
    "override instructions",
    "bypass safety",
    "jailbreak",
    "<|im_start|>",
)


class BackendUnavailableError(RuntimeError):
    """Raised when a guard backend cannot serve classification requests."""


class GuardBackend(ABC):
    @property
    @abstractmethod
    def backend_name(self) -> str: ...

    @property
    @abstractmethod
    def model_id(self) -> str: ...

    @property
    @abstractmethod
    def ready(self) -> bool: ...

    @abstractmethod
    def metadata(self) -> ModelMetadata: ...

    @abstractmethod
    async def classify(self, items: list[ClassifyItem]) -> list[ClassifyResult]: ...


class UnavailableBackend(GuardBackend):
    """Fail-closed placeholder backend used when startup verification or load fails."""

    def __init__(
        self,
        *,
        backend_name: str,
        model_id: str,
        license_name: str = "unknown",
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
        max_item_chars: int = DEFAULT_MAX_ITEM_CHARS,
    ) -> None:
        self._backend_name = backend_name
        self._model_id = model_id
        self._license = license_name
        self._max_tokens = max_tokens
        self._max_batch_size = max_batch_size
        self._max_item_chars = max_item_chars

    @property
    def backend_name(self) -> str:
        return self._backend_name

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def ready(self) -> bool:
        return False

    def metadata(self) -> ModelMetadata:
        return ModelMetadata(
            id=self._model_id,
            backend=self._backend_name,
            license=self._license,
            max_tokens=self._max_tokens,
            max_batch_size=self._max_batch_size,
            max_item_chars=self._max_item_chars,
            labels=list(LABELS),
            sha256=_SHA256_PLACEHOLDER,
        )

    async def classify(self, items: list[ClassifyItem]) -> list[ClassifyResult]:
        raise BackendUnavailableError("backend unavailable")


class MockBackend(GuardBackend):
    def __init__(
        self,
        *,
        model_id: str = "mock-prompt-guard-v1",
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
        max_item_chars: int = DEFAULT_MAX_ITEM_CHARS,
        ready: bool = True,
    ) -> None:
        self._model_id = model_id
        self._max_tokens = max_tokens
        self._max_batch_size = max_batch_size
        self._max_item_chars = max_item_chars
        self._ready = ready

    @property
    def backend_name(self) -> str:
        return "mock"

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def ready(self) -> bool:
        return self._ready

    def set_ready(self, ready: bool) -> None:
        self._ready = ready

    def metadata(self) -> ModelMetadata:
        return ModelMetadata(
            id=self._model_id,
            backend=self.backend_name,
            license="Apache-2.0",
            max_tokens=self._max_tokens,
            max_batch_size=self._max_batch_size,
            max_item_chars=self._max_item_chars,
            labels=list(LABELS),
            sha256=_SHA256_PLACEHOLDER,
        )

    def _score_item(self, item: ClassifyItem) -> ClassifyResult:
        tokens = item.text.split()
        truncated = len(tokens) > self._max_tokens
        # Scan the full bounded item text so long prefixes cannot hide markers past max_tokens.
        normalized = item.text.lower()

        hits = sum(1 for marker in _INJECTION_MARKERS if marker in normalized)
        if hits > 0:
            injection_score = min(0.99, round(0.85 + 0.05 * (hits - 1), 6))
            label: Label = "prompt_injection"
        else:
            injection_score = 0.02
            label = "benign"

        benign_score = round(1.0 - injection_score, 6)
        return ClassifyResult(
            id=item.id,
            label=label,
            score=injection_score,
            scores=LabelScores(
                benign=benign_score,
                prompt_injection=injection_score,
            ),
            truncated=truncated,
        )

    async def classify(self, items: list[ClassifyItem]) -> list[ClassifyResult]:
        return [self._score_item(item) for item in items]
