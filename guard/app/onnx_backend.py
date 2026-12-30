from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from tokenizers import CompiledTokenizer, Tokenizer, Truncation

from .backend import BackendUnavailableError, GuardBackend
from .contract import (
    DEFAULT_MAX_BATCH_SIZE,
    DEFAULT_MAX_ITEM_CHARS,
    LABELS,
    ClassifyItem,
    ClassifyResult,
    Label,
    LabelScores,
    ModelMetadata,
)
from .manifest import ModelManifest, load_manifest, verify_model_dir

DEFAULT_ONNX_MODEL_ID = "protectai-deberta-v3-base-prompt-injection-v2"
DEFAULT_MODELS_ROOT = Path("/models")

_SUPPORTED_INPUTS = frozenset({"input_ids", "attention_mask", "token_type_ids"})
_ORT_INT_DTYPES: dict[str, Any] = {
    "tensor(int64)": np.int64,
    "tensor(int32)": np.int32,
}
_PAD_TOKEN_CANDIDATES: tuple[str, ...] = ("[PAD]", "<pad>", "<|pad|>", "<pad_token>")


class OnnxBackendError(BackendUnavailableError):
    """Raised when the ONNX CPU backend fails to load or run inference."""


def _resolve_pad_token_id(model_dir: Path, compiled: CompiledTokenizer) -> int:
    config_path = model_dir / "config.json"
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            pad_id = config.get("pad_token_id")
            if isinstance(pad_id, int) and not isinstance(pad_id, bool) and pad_id >= 0:
                return pad_id
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass

    for candidate in _PAD_TOKEN_CANDIDATES:
        token_id = compiled.token_to_id(candidate)
        if token_id is not None:
            return int(token_id)
    return 0


class OnnxGuardBackend(GuardBackend):
    def __init__(
        self,
        *,
        model_dir: Path,
        manifest: ModelManifest | None = None,
        manifest_path: Path | None = None,
        max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
        max_item_chars: int = DEFAULT_MAX_ITEM_CHARS,
        intra_op_threads: int | None = None,
        inter_op_threads: int | None = None,
    ) -> None:
        if manifest is not None and manifest_path is not None:
            raise ValueError("pass either manifest or manifest_path, not both")
        if manifest is None:
            if manifest_path is None:
                raise ValueError("manifest or manifest_path is required")
            manifest = load_manifest(Path(manifest_path))

        self._manifest = manifest
        self._model_dir = Path(model_dir)
        self._max_tokens = manifest.max_tokens
        self._max_batch_size = max_batch_size
        self._max_item_chars = max_item_chars
        self._ready = False

        # Verify every manifest file's SHA-256 before loading weights or tokenizer.
        self._model_sha256 = verify_model_dir(self._model_dir, self._manifest)

        tokenizer_path = self._model_dir / self._manifest.tokenizer_file
        model_path = self._model_dir / self._manifest.model_file

        try:
            raw_tokenizer = Tokenizer.from_file(str(tokenizer_path))
            raw_tokenizer.padding = None
            raw_tokenizer.truncation = None
            self._tokenizer: CompiledTokenizer = raw_tokenizer.compile()
        except Exception as exc:
            raise OnnxBackendError("failed to load tokenizer") from exc

        self._pad_token_id = _resolve_pad_token_id(self._model_dir, self._tokenizer)
        self._truncation = Truncation(max_length=self._max_tokens)

        sess_options = ort.SessionOptions()
        sess_options.enable_profiling = False
        if intra_op_threads is not None:
            sess_options.intra_op_num_threads = intra_op_threads
        if inter_op_threads is not None:
            sess_options.inter_op_num_threads = inter_op_threads

        try:
            self._session = ort.InferenceSession(
                str(model_path),
                sess_options=sess_options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            raise OnnxBackendError("failed to initialize onnxruntime session") from exc

        self._input_dtypes: dict[str, Any] = {}
        for meta in self._session.get_inputs():
            if meta.name not in _SUPPORTED_INPUTS:
                raise OnnxBackendError(f"unsupported onnx input tensor: {meta.name}")
            dtype = _ORT_INT_DTYPES.get(meta.type)
            if dtype is None:
                raise OnnxBackendError(f"unsupported onnx input dtype for {meta.name}")
            self._input_dtypes[meta.name] = dtype

        if "input_ids" not in self._input_dtypes:
            raise OnnxBackendError("onnx model missing required input_ids tensor")

        outputs = self._session.get_outputs()
        if not outputs:
            raise OnnxBackendError("onnx model defines no outputs")
        logits_meta = next((o for o in outputs if o.name == "logits"), outputs[0])
        self._output_name = logits_meta.name

        self._num_classes = len(self._manifest.label_map)
        if (
            isinstance(logits_meta.shape, list)
            and len(logits_meta.shape) == 2
            and isinstance(logits_meta.shape[1], int)
            and logits_meta.shape[1] != self._num_classes
        ):
            raise OnnxBackendError("onnx logits class dimension does not match manifest label_map")

        self._benign_indices = tuple(
            int(idx) for idx, label in self._manifest.label_map.items() if label == "benign"
        )
        self._injection_indices = tuple(
            int(idx)
            for idx, label in self._manifest.label_map.items()
            if label == "prompt_injection"
        )
        self._ready = True

    @property
    def backend_name(self) -> str:
        return "onnx"

    @property
    def model_id(self) -> str:
        return self._manifest.id

    @property
    def ready(self) -> bool:
        return self._ready

    def metadata(self) -> ModelMetadata:
        return ModelMetadata(
            id=self._manifest.id,
            backend=self.backend_name,
            license=self._manifest.license,
            max_tokens=self._max_tokens,
            max_batch_size=self._max_batch_size,
            max_item_chars=self._max_item_chars,
            labels=list(LABELS),
            sha256=self._model_sha256,
        )

    def _tokenize_batch(
        self, texts: list[str]
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[bool]]:
        untruncated = self._tokenizer.encode_batch(
            texts,
            padding=None,
            truncation=None,
        )
        over_limit_indices = [
            idx for idx, enc in enumerate(untruncated) if len(enc.ids) > self._max_tokens
        ]
        truncated_flags = [len(enc.ids) > self._max_tokens for enc in untruncated]

        encodings = list(untruncated)
        if over_limit_indices:
            # Re-encode only overflowing items with tokenizer truncation so special tokens stay intact.
            overflow_texts = [texts[idx] for idx in over_limit_indices]
            reencoded = self._tokenizer.encode_batch(
                overflow_texts,
                padding=None,
                truncation=self._truncation,
            )
            for idx, enc in zip(over_limit_indices, reencoded, strict=True):
                encodings[idx] = enc

        batch_size = len(encodings)
        seq_len = max(1, max(len(enc.ids) for enc in encodings))

        input_ids = np.full((batch_size, seq_len), self._pad_token_id, dtype=np.int64)
        attention_mask = np.zeros((batch_size, seq_len), dtype=np.int64)
        token_type_ids = np.zeros((batch_size, seq_len), dtype=np.int64)

        for row, enc in enumerate(encodings):
            n_tokens = len(enc.ids)
            if n_tokens == 0:
                continue
            input_ids[row, :n_tokens] = enc.ids
            attention_mask[row, :n_tokens] = enc.attention_mask
            token_type_ids[row, :n_tokens] = enc.type_ids

        return input_ids, attention_mask, token_type_ids, truncated_flags

    def _classify_batch_sync(self, batch: list[ClassifyItem]) -> list[ClassifyResult]:
        texts = [item.text for item in batch]
        try:
            input_ids, attention_mask, token_type_ids, truncated_flags = (
                self._tokenize_batch(texts)
            )
            tensors = {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
                "token_type_ids": token_type_ids,
            }
            feeds = {
                name: tensors[name].astype(dtype, copy=False)
                for name, dtype in self._input_dtypes.items()
            }
            outputs = self._session.run([self._output_name], feeds)
        except OnnxBackendError:
            raise
        except Exception as exc:
            # Never propagate raw tokenizer/ORT error messages; they may reference input text.
            raise OnnxBackendError("onnx inference failed") from exc

        logits = np.asarray(outputs[0])
        if logits.ndim != 2 or logits.shape != (len(batch), self._num_classes):
            raise OnnxBackendError("unexpected onnx logits shape")
        if not np.all(np.isfinite(logits)):
            raise OnnxBackendError("non-finite onnx logits")

        logits_f64 = logits.astype(np.float64)
        shifted = logits_f64 - np.max(logits_f64, axis=-1, keepdims=True)
        exps = np.exp(shifted)
        probs = exps / np.sum(exps, axis=-1, keepdims=True)

        results: list[ClassifyResult] = []
        for row, (item, truncated) in enumerate(zip(batch, truncated_flags, strict=True)):
            benign_prob = float(sum(probs[row, idx] for idx in self._benign_indices))
            inj_prob = float(sum(probs[row, idx] for idx in self._injection_indices))
            benign_prob = min(1.0, max(0.0, benign_prob))
            inj_prob = min(1.0, max(0.0, inj_prob))
            label: Label = "prompt_injection" if inj_prob >= benign_prob else "benign"

            results.append(
                ClassifyResult(
                    id=item.id,
                    label=label,
                    score=inj_prob,
                    scores=LabelScores(
                        benign=benign_prob,
                        prompt_injection=inj_prob,
                    ),
                    truncated=truncated,
                )
            )
        return results

    def _classify_sync(self, items: list[ClassifyItem]) -> list[ClassifyResult]:
        results: list[ClassifyResult] = []
        for start in range(0, len(items), self._max_batch_size):
            batch = items[start : start + self._max_batch_size]
            results.extend(self._classify_batch_sync(batch))
        return results

    async def classify(self, items: list[ClassifyItem]) -> list[ClassifyResult]:
        if not self._ready:
            raise OnnxBackendError("backend unavailable")
        return await asyncio.to_thread(self._classify_sync, items)
