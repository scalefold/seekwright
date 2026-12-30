from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, TextIO

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import VERSION
from .backend import (
    BackendUnavailableError,
    GuardBackend,
    MockBackend,
    UnavailableBackend,
)
from .contract import (
    DEFAULT_MAX_BATCH_SIZE,
    DEFAULT_MAX_INFLIGHT,
    DEFAULT_MAX_ITEM_CHARS,
    MAX_BODY_BYTES,
    ClassifyRequest,
    ClassifyResponse,
    HealthResponse,
    ModelsResponse,
)
from .manifest import ManifestError, find_manifest, load_manifest

_DEFAULT_MOCK_MODEL_ID = "mock-prompt-guard-v1"
_DEFAULT_ONNX_MODEL_ID = "protectai-deberta-v3-base-prompt-injection-v2"
_DEFAULT_MODELS_ROOT = Path("/models")

_STATUS_ERROR_MESSAGES: dict[int, str] = {
    400: "bad request",
    401: "unauthorized",
    403: "forbidden",
    404: "not found",
    405: "method not allowed",
    413: "request body too large",
    415: "unsupported media type",
    429: "too many concurrent requests",
    500: "internal error",
    503: "service unavailable",
}


class InflightGate:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("GUARD_MAX_INFLIGHT must be >= 1")
        self._limit = limit
        self._sem = asyncio.Semaphore(limit)

    @property
    def limit(self) -> int:
        return self._limit

    async def try_acquire(self) -> bool:
        # No await between locked() and acquire(), so saturation rejects immediately without queuing.
        if self._sem.locked():
            return False
        await self._sem.acquire()
        return True

    def release(self) -> None:
        self._sem.release()


def _parse_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    return value


def _parse_optional_positive_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    return value


def _log_event(
    stream: TextIO,
    level: str,
    event: str,
    **fields: Any,
) -> None:
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": level,
        "event": event,
    }
    record.update(fields)
    stream.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
    stream.flush()


def _error_response(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


def _bearer_matches(header_value: str | None, expected_key_bytes: bytes) -> bool:
    if not header_value:
        return False
    parts = header_value.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    token = parts[1].strip()
    if not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), expected_key_bytes)


def _build_backend_from_config(
    *,
    backend_name: str | None,
    model_id: str | None,
    model_dir: str | Path | None,
    manifest_path: str | Path | None,
    max_batch_size: int,
    max_item_chars: int,
    stderr_stream: TextIO,
) -> GuardBackend:
    selected = (
        backend_name
        if backend_name is not None
        else os.environ.get("GUARD_BACKEND", "mock")
    ).strip().lower() or "mock"

    if selected == "mock":
        resolved_model_id = (
            model_id
            if model_id is not None
            else os.environ.get("GUARD_MODEL_ID", "")
        ).strip() or _DEFAULT_MOCK_MODEL_ID
        return MockBackend(
            model_id=resolved_model_id,
            max_batch_size=max_batch_size,
            max_item_chars=max_item_chars,
        )

    if selected != "onnx":
        raise ValueError("GUARD_BACKEND must be 'mock' or 'onnx'")

    from .onnx_backend import OnnxGuardBackend

    explicit_model_id = (
        model_id
        if model_id is not None
        else os.environ.get("GUARD_MODEL_ID", "")
    ).strip()
    explicit_manifest = (
        str(manifest_path)
        if manifest_path is not None
        else os.environ.get("GUARD_MANIFEST_PATH", "")
    ).strip()
    explicit_model_dir = (
        str(model_dir)
        if model_dir is not None
        else os.environ.get("GUARD_MODEL_DIR", "")
    ).strip()

    fallback_model_id = explicit_model_id or _DEFAULT_ONNX_MODEL_ID
    intra_threads = _parse_optional_positive_int("GUARD_ONNX_INTRA_OP_THREADS")
    inter_threads = _parse_optional_positive_int("GUARD_ONNX_INTER_OP_THREADS")

    manifest_obj = None
    try:
        resolved_manifest_path = (
            Path(explicit_manifest)
            if explicit_manifest
            else find_manifest(fallback_model_id)
        )
        manifest_obj = load_manifest(resolved_manifest_path)
        resolved_model_id = manifest_obj.id
        resolved_model_dir = (
            Path(explicit_model_dir)
            if explicit_model_dir
            else _DEFAULT_MODELS_ROOT / resolved_model_id
        )
        return OnnxGuardBackend(
            model_dir=resolved_model_dir,
            manifest=manifest_obj,
            max_batch_size=max_batch_size,
            max_item_chars=max_item_chars,
            intra_op_threads=intra_threads,
            inter_op_threads=inter_threads,
        )
    except (ManifestError, BackendUnavailableError, OSError) as exc:
        _log_event(
            stderr_stream,
            "error",
            "backend_init_failed",
            backend="onnx",
            model_id=manifest_obj.id if manifest_obj is not None else fallback_model_id,
            exc_type=type(exc).__name__,
        )
        return UnavailableBackend(
            backend_name="onnx",
            model_id=manifest_obj.id if manifest_obj is not None else fallback_model_id,
            license_name=manifest_obj.license if manifest_obj is not None else "unknown",
            max_tokens=manifest_obj.max_tokens if manifest_obj is not None else 512,
            max_batch_size=max_batch_size,
            max_item_chars=max_item_chars,
        )


def create_app(
    *,
    backend: GuardBackend | None = None,
    backend_name: str | None = None,
    model_id: str | None = None,
    model_dir: str | Path | None = None,
    manifest_path: str | Path | None = None,
    api_key: str | None = None,
    max_inflight: int | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    log_stream: TextIO | None = None,
) -> FastAPI:
    resolved_max_inflight = (
        max_inflight
        if max_inflight is not None
        else _parse_positive_int("GUARD_MAX_INFLIGHT", DEFAULT_MAX_INFLIGHT)
    )
    resolved_batch_size = _parse_positive_int(
        "GUARD_MAX_BATCH_SIZE", DEFAULT_MAX_BATCH_SIZE
    )
    resolved_item_chars = _parse_positive_int(
        "GUARD_MAX_ITEM_CHARS", DEFAULT_MAX_ITEM_CHARS
    )
    stderr_stream = log_stream if log_stream is not None else sys.stderr

    active_backend: GuardBackend = (
        backend
        if backend is not None
        else _build_backend_from_config(
            backend_name=backend_name,
            model_id=model_id,
            model_dir=model_dir,
            manifest_path=manifest_path,
            max_batch_size=resolved_batch_size,
            max_item_chars=resolved_item_chars,
            stderr_stream=stderr_stream,
        )
    )

    raw_key = (
        api_key
        if api_key is not None
        else os.environ.get("SEEKWRIGHT_GUARD_API_KEY", "")
    )
    expected_key_bytes = raw_key.strip().encode("utf-8") if raw_key.strip() else None
    gate = InflightGate(resolved_max_inflight)

    # Unauthenticated mode is intended only for isolated internal networks;
    # keep startup permissive for internal Compose overlays, but warn clearly on stderr.
    if expected_key_bytes is None:
        _log_event(
            stderr_stream,
            "warn",
            "auth_disabled",
            detail="SEEKWRIGHT_GUARD_API_KEY is unset; unauthenticated mode is intended only for isolated internal networks",
        )

    app = FastAPI(
        title="seekwright-guard",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next: Any) -> Any:
        if expected_key_bytes is not None and request.url.path != "/healthz":
            if not _bearer_matches(
                request.headers.get("authorization"), expected_key_bytes
            ):
                _log_event(
                    stderr_stream,
                    "warn",
                    "auth_rejected",
                    method=request.method,
                    path=request.url.path,
                    status=401,
                )
                return _error_response(401, "unauthorized")
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Never forward FastAPI's validation details; they echo raw input text.
        _log_event(
            stderr_stream,
            "warn",
            "request_invalid",
            method=request.method,
            path=request.url.path,
            status=400,
        )
        return _error_response(400, "invalid request payload")

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        message = _STATUS_ERROR_MESSAGES.get(exc.status_code, "request failed")
        _log_event(
            stderr_stream,
            "warn",
            "http_error",
            method=request.method,
            path=request.url.path,
            status=exc.status_code,
        )
        return _error_response(exc.status_code, message)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        _log_event(
            stderr_stream,
            "error",
            "unhandled_error",
            method=request.method,
            path=request.url.path,
            status=500,
            exc_type=type(exc).__name__,
        )
        return _error_response(500, "internal error")

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        ready = active_backend.ready
        payload = HealthResponse(
            status="ok" if ready else "unavailable",
            version=VERSION,
            backend=active_backend.backend_name,
            model_id=active_backend.model_id,
            ready=ready,
        )
        return JSONResponse(
            status_code=200 if ready else 503,
            content=payload.model_dump(),
        )

    @app.get("/v1/models", response_model=ModelsResponse)
    async def list_models() -> ModelsResponse:
        return ModelsResponse(models=[active_backend.metadata()])

    @app.post("/v1/classify", response_model=ClassifyResponse)
    async def classify(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="invalid_content_type",
                status=415,
            )
            return _error_response(415, _STATUS_ERROR_MESSAGES[415])

        content_length_raw = request.headers.get("content-length")
        if content_length_raw is not None:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                _log_event(
                    stderr_stream,
                    "warn",
                    "classify_rejected",
                    reason="invalid_content_length",
                    status=400,
                )
                return _error_response(400, "invalid content-length header")
            if content_length < 0:
                return _error_response(400, "invalid content-length header")
            if content_length > max_body_bytes:
                _log_event(
                    stderr_stream,
                    "warn",
                    "classify_rejected",
                    reason="body_too_large",
                    status=413,
                )
                return _error_response(413, "request body too large")

        chunks: list[bytes] = []
        total_bytes = 0
        async for chunk in request.stream():
            total_bytes += len(chunk)
            if total_bytes > max_body_bytes:
                _log_event(
                    stderr_stream,
                    "warn",
                    "classify_rejected",
                    reason="body_too_large",
                    status=413,
                )
                return _error_response(413, "request body too large")
            chunks.append(chunk)

        body_bytes = b"".join(chunks)
        try:
            raw_payload = json.loads(body_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="invalid_json",
                status=400,
            )
            return _error_response(400, "invalid json payload")

        if not isinstance(raw_payload, dict):
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="invalid_payload",
                status=400,
            )
            return _error_response(400, "invalid request payload")

        try:
            parsed = ClassifyRequest.model_validate(raw_payload)
        except ValidationError:
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="schema_validation",
                status=400,
            )
            return _error_response(400, "invalid request payload")

        meta = active_backend.metadata()
        if len(parsed.items) > meta.max_batch_size:
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="batch_size_exceeded",
                batch_size=len(parsed.items),
                status=400,
            )
            return _error_response(400, "batch size exceeds limit")

        if any(len(item.text) > meta.max_item_chars for item in parsed.items):
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="item_chars_exceeded",
                batch_size=len(parsed.items),
                status=400,
            )
            return _error_response(400, "item text exceeds character limit")

        if not active_backend.ready:
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="backend_unavailable",
                status=503,
            )
            return _error_response(503, "backend unavailable")

        acquired = await gate.try_acquire()
        if not acquired:
            _log_event(
                stderr_stream,
                "warn",
                "classify_rejected",
                reason="inflight_saturated",
                max_inflight=gate.limit,
                status=429,
            )
            return _error_response(429, "too many concurrent requests")

        started = time.perf_counter()
        try:
            results = await active_backend.classify(parsed.items)
        except BackendUnavailableError as exc:
            _log_event(
                stderr_stream,
                "error",
                "classify_failed",
                backend=active_backend.backend_name,
                model_id=active_backend.model_id,
                batch_size=len(parsed.items),
                exc_type=type(exc).__name__,
                status=503,
            )
            return _error_response(503, "backend unavailable")
        finally:
            gate.release()

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        _log_event(
            stderr_stream,
            "info",
            "classify_ok",
            backend=active_backend.backend_name,
            model_id=active_backend.model_id,
            batch_size=len(parsed.items),
            ms=elapsed_ms,
            status=200,
        )
        response = ClassifyResponse(
            model=active_backend.model_id,
            results=results,
            ms=elapsed_ms,
        )
        return JSONResponse(status_code=200, content=response.model_dump())

    return app


app = create_app()
