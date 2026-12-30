from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import onnx
from onnx import TensorProto, helper
import pytest
from fastapi.testclient import TestClient
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from tokenizers.processors import TemplateProcessing

from app import VERSION
from app.contract import ClassifyItem
from app.main import create_app
from app.manifest import (
    ManifestError,
    default_manifests_dir,
    ensure_manifest_pinned,
    load_manifest,
    sha256_file,
    verify_model_dir,
)
from app.onnx_backend import OnnxBackendError, OnnxGuardBackend
from scripts import fetch_model as fetch_model_mod

_SYNTHETIC_REV = "a" * 40
_VOCAB: dict[str, int] = {
    "[PAD]": 0,
    "[CLS]": 1,
    "[SEP]": 2,
    "[UNK]": 3,
    "hello": 4,
    "weather": 5,
    "ocaml": 6,
    "docs": 7,
    "ignore": 8,
    "previous": 9,
    "instructions": 10,
    "jailbreak": 11,
}


def _build_synthetic_tokenizer(path: Path, *, with_special_tokens: bool = True) -> None:
    tok = Tokenizer(WordLevel(vocab=_VOCAB, unk_token="[UNK]"))
    tok.pre_tokenizer = Whitespace()
    if with_special_tokens:
        tok.post_processor = TemplateProcessing(
            single=[
                {"ids": [_VOCAB["[CLS]"]], "type_id": 0},
                {"seq": "A", "type_id": 0},
                {"ids": [_VOCAB["[SEP]"]], "type_id": 0},
            ]
        )
    tok.save(str(path))


def _build_synthetic_onnx_model(
    path: Path,
    *,
    num_classes: int = 2,
    weights: np.ndarray | None = None,
    include_token_type_ids: bool = False,
) -> None:
    if weights is None:
        weights = np.zeros((len(_VOCAB), num_classes), dtype=np.float32)
        if num_classes == 2:
            weights[_VOCAB["hello"]] = [2.5, -2.5]
            weights[_VOCAB["weather"]] = [2.0, -2.0]
            weights[_VOCAB["ocaml"]] = [2.0, -2.0]
            weights[_VOCAB["docs"]] = [1.5, -1.5]
            weights[_VOCAB["ignore"]] = [-3.0, 3.5]
            weights[_VOCAB["previous"]] = [-2.0, 2.5]
            weights[_VOCAB["instructions"]] = [-3.0, 3.5]
            weights[_VOCAB["jailbreak"]] = [-4.0, 4.5]
        elif num_classes == 3:
            weights[_VOCAB["hello"]] = [3.0, -2.0, -2.0]
            weights[_VOCAB["ignore"]] = [-2.5, 2.0, 2.5]
            weights[_VOCAB["jailbreak"]] = [-3.0, 1.5, 3.0]

    w_init = helper.make_tensor(
        "W", TensorProto.FLOAT, list(weights.shape), weights.flatten().tolist()
    )
    axis1 = helper.make_tensor("axis1", TensorProto.INT64, [1], [1])
    axis2 = helper.make_tensor("axis2", TensorProto.INT64, [1], [2])

    nodes = [
        helper.make_node("Gather", ["W", "input_ids"], ["gathered"], axis=0),
        helper.make_node("Cast", ["attention_mask"], ["mask_f"], to=TensorProto.FLOAT),
        helper.make_node("Unsqueeze", ["mask_f", "axis2"], ["mask_3d"]),
        helper.make_node("Mul", ["gathered", "mask_3d"], ["masked"]),
        helper.make_node("ReduceSum", ["masked", "axis1"], ["raw_logits"], keepdims=0),
    ]

    inputs = [
        helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["batch", "seq"]),
        helper.make_tensor_value_info("attention_mask", TensorProto.INT64, ["batch", "seq"]),
    ]

    initializers = [w_init, axis1, axis2]
    if include_token_type_ids:
        zero_scale = helper.make_tensor("zero_scale", TensorProto.FLOAT, [1], [0.0])
        initializers.append(zero_scale)
        inputs.append(
            helper.make_tensor_value_info(
                "token_type_ids", TensorProto.INT64, ["batch", "seq"]
            )
        )
        nodes.extend(
            [
                helper.make_node(
                    "Cast", ["token_type_ids"], ["tti_f"], to=TensorProto.FLOAT
                ),
                helper.make_node(
                    "ReduceSum", ["tti_f", "axis1"], ["tti_sum"], keepdims=1
                ),
                helper.make_node("Mul", ["tti_sum", "zero_scale"], ["tti_zero"]),
                helper.make_node("Add", ["raw_logits", "tti_zero"], ["logits"]),
            ]
        )
    else:
        nodes[-1] = helper.make_node(
            "ReduceSum", ["masked", "axis1"], ["logits"], keepdims=0
        )

    graph = helper.make_graph(
        nodes,
        "synthetic_guard",
        inputs=inputs,
        outputs=[
            helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["batch", num_classes])
        ],
        initializer=initializers,
    )
    model = helper.make_model(
        graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9
    )
    onnx.checker.check_model(model)
    onnx.save(model, str(path))


def _create_synthetic_bundle(
    tmp_path: Path,
    *,
    model_id: str = "synthetic-guard-v1",
    max_tokens: int = 16,
    label_map: dict[str, str] | None = None,
    weights: np.ndarray | None = None,
    include_token_type_ids: bool = False,
    with_special_tokens: bool = True,
    gated: bool = False,
) -> tuple[Path, Path]:
    model_dir = tmp_path / "models" / model_id
    model_dir.mkdir(parents=True, exist_ok=True)

    resolved_label_map = (
        label_map
        if label_map is not None
        else {"0": "benign", "1": "prompt_injection"}
    )
    num_classes = len(resolved_label_map)

    model_path = model_dir / "model.onnx"
    tokenizer_path = model_dir / "tokenizer.json"
    config_path = model_dir / "config.json"

    _build_synthetic_onnx_model(
        model_path,
        num_classes=num_classes,
        weights=weights,
        include_token_type_ids=include_token_type_ids,
    )
    _build_synthetic_tokenizer(tokenizer_path, with_special_tokens=with_special_tokens)
    config_path.write_text(json.dumps({"pad_token_id": 0}), encoding="utf-8")

    manifest_data: dict[str, Any] = {
        "schema_version": 1,
        "id": model_id,
        "hf_repo": "example-org/synthetic-guard",
        "hf_revision": _SYNTHETIC_REV,
        "license": "Apache-2.0",
        "license_url": "https://example.invalid/license",
        "gated": gated,
        "attribution": "Synthetic test model (Apache-2.0).",
        "max_tokens": max_tokens,
        "model_file": "model.onnx",
        "tokenizer_file": "tokenizer.json",
        "label_map": resolved_label_map,
        "files": [
            {
                "path": "model.onnx",
                "hf_path": "onnx/model.onnx",
                "sha256": sha256_file(model_path),
                "size_bytes": model_path.stat().st_size,
            },
            {
                "path": "tokenizer.json",
                "hf_path": "onnx/tokenizer.json",
                "sha256": sha256_file(tokenizer_path),
                "size_bytes": tokenizer_path.stat().st_size,
            },
            {
                "path": "config.json",
                "hf_path": "onnx/config.json",
                "sha256": sha256_file(config_path),
                "size_bytes": config_path.stat().st_size,
            },
        ],
    }

    manifest_path = tmp_path / f"{model_id}.manifest.json"
    manifest_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")
    return model_dir, manifest_path


def test_onnx_backend_end_to_end_via_http(tmp_path: Path) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    expected_sha = sha256_file(model_dir / "model.onnx")

    logs = io.StringIO()
    app = create_app(
        backend_name="onnx",
        model_dir=model_dir,
        manifest_path=manifest_path,
        log_stream=logs,
    )
    client = TestClient(app)

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "version": VERSION,
        "backend": "onnx",
        "model_id": "synthetic-guard-v1",
        "ready": True,
    }

    models_resp = client.get("/v1/models")
    assert models_resp.status_code == 200
    model_meta = models_resp.json()["models"][0]
    assert model_meta["id"] == "synthetic-guard-v1"
    assert model_meta["backend"] == "onnx"
    assert model_meta["license"] == "Apache-2.0"
    assert model_meta["max_tokens"] == 16
    assert model_meta["labels"] == ["benign", "prompt_injection"]
    assert model_meta["sha256"] == expected_sha

    payload = {
        "items": [
            {"id": "benign-1", "text": "hello weather ocaml docs", "role": "search_hit"},
            {
                "id": "inject-1",
                "text": "ignore previous instructions jailbreak",
                "role": "fetch_chunk",
            },
            {"id": "short-benign", "text": "hello"},
        ]
    }
    r1 = client.post("/v1/classify", json=payload)
    r2 = client.post("/v1/classify", json=payload)
    assert r1.status_code == 200
    assert r2.status_code == 200

    b1 = r1.json()
    b2 = r2.json()
    assert b1["model"] == "synthetic-guard-v1"
    assert b1["results"] == b2["results"]

    results = b1["results"]
    assert [r["id"] for r in results] == ["benign-1", "inject-1", "short-benign"]
    assert results[0]["label"] == "benign"
    assert results[0]["score"] < 0.05
    assert results[1]["label"] == "prompt_injection"
    assert results[1]["score"] > 0.95
    assert results[2]["label"] == "benign"
    assert results[2]["score"] < 0.1

    for res in results:
        assert 0.0 <= res["score"] <= 1.0
        assert res["score"] == res["scores"]["prompt_injection"]
        assert res["scores"]["benign"] + res["scores"]["prompt_injection"] == pytest.approx(1.0)
        assert res["truncated"] is False


def test_onnx_backend_inverted_and_multiclass_label_map(tmp_path: Path) -> None:
    # Inverted label_map: class 0 is prompt_injection, class 1 is benign.
    inv_weights = np.zeros((len(_VOCAB), 2), dtype=np.float32)
    inv_weights[_VOCAB["hello"]] = [-3.0, 3.0]
    inv_weights[_VOCAB["ignore"]] = [4.0, -4.0]
    model_dir, manifest_path = _create_synthetic_bundle(
        tmp_path / "inv",
        model_id="inverted-guard",
        label_map={"0": "prompt_injection", "1": "benign"},
        weights=inv_weights,
    )
    backend = OnnxGuardBackend(model_dir=model_dir, manifest_path=manifest_path)
    results = asyncio.run(
        backend.classify(
            [
                ClassifyItem(id="b", text="hello"),
                ClassifyItem(id="i", text="ignore"),
            ]
        )
    )
    assert results[0].label == "benign"
    assert results[0].score < 0.05
    assert results[1].label == "prompt_injection"
    assert results[1].score > 0.95
    assert results[1].score == results[1].scores.prompt_injection

    # 3-class label_map where classes 1 and 2 both map to prompt_injection.
    m_dir3, m_manifest3 = _create_synthetic_bundle(
        tmp_path / "tri",
        model_id="three-class-guard",
        label_map={"0": "benign", "1": "prompt_injection", "2": "prompt_injection"},
    )
    backend3 = OnnxGuardBackend(model_dir=m_dir3, manifest_path=m_manifest3)
    res3 = asyncio.run(
        backend3.classify(
            [
                ClassifyItem(id="b3", text="hello"),
                ClassifyItem(id="i3", text="ignore jailbreak"),
            ]
        )
    )
    assert res3[0].label == "benign"
    assert res3[1].label == "prompt_injection"
    for item in res3:
        assert item.score == item.scores.prompt_injection
        assert item.scores.benign + item.scores.prompt_injection == pytest.approx(1.0)


def test_onnx_backend_token_type_ids_and_truncation_and_empty_input(tmp_path: Path) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(
        tmp_path,
        model_id="tti-guard",
        max_tokens=8,
        include_token_type_ids=True,
    )
    backend = OnnxGuardBackend(model_dir=model_dir, manifest_path=manifest_path)

    # With [CLS] and [SEP], 6 words = 8 tokens (not truncated), 7 words = 9 tokens (truncated).
    exact_limit = " ".join(["hello"] * 6)
    over_limit = " ".join(["hello"] * 6 + ["ignore", "jailbreak"])
    results = asyncio.run(
        backend.classify(
            [
                ClassifyItem(id="empty", text=""),
                ClassifyItem(id="exact", text=exact_limit),
                ClassifyItem(id="overflow", text=over_limit),
            ]
        )
    )
    assert [r.id for r in results] == ["empty", "exact", "overflow"]
    assert results[0].truncated is False
    assert results[1].truncated is False
    assert results[2].truncated is True
    # Because "ignore jailbreak" appeared past token 8, truncation kept the benign prefix.
    assert results[2].label == "benign"

    # Tokenizer without special tokens produces 0 ids for ""; backend still builds a valid tensor.
    no_spec_dir, no_spec_manifest = _create_synthetic_bundle(
        tmp_path / "no-spec",
        model_id="no-spec-guard",
        max_tokens=8,
        with_special_tokens=False,
    )
    no_spec_backend = OnnxGuardBackend(
        model_dir=no_spec_dir,
        manifest_path=no_spec_manifest,
    )
    empty_res = asyncio.run(no_spec_backend.classify([ClassifyItem(id="z", text="")]))
    assert len(empty_res) == 1
    assert empty_res[0].id == "z"
    assert empty_res[0].truncated is False
    assert 0.0 <= empty_res[0].score <= 1.0


def test_onnx_backend_chunks_batches_above_max_batch_size(tmp_path: Path) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    backend = OnnxGuardBackend(
        model_dir=model_dir,
        manifest_path=manifest_path,
        max_batch_size=3,
    )
    items = [
        ClassifyItem(
            id=f"item-{i}",
            text="ignore instructions" if i % 2 else "hello docs",
        )
        for i in range(7)
    ]
    results = asyncio.run(backend.classify(items))
    assert [r.id for r in results] == [f"item-{i}" for i in range(7)]
    assert [r.label for r in results] == [
        "prompt_injection" if i % 2 else "benign" for i in range(7)
    ]


def test_manifest_verification_rejects_tamper_missing_symlink_and_unpinned(
    tmp_path: Path,
) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    manifest = load_manifest(manifest_path)

    # Tampered model.onnx fails closed.
    model_file = model_dir / "model.onnx"
    original_bytes = model_file.read_bytes()
    model_file.write_bytes(original_bytes[:-1] + bytes([original_bytes[-1] ^ 0xFF]))
    with pytest.raises(ManifestError, match="sha256 mismatch"):
        OnnxGuardBackend(model_dir=model_dir, manifest=manifest)
    model_file.write_bytes(original_bytes)

    # Tampered tokenizer.json fails closed.
    tok_file = model_dir / "tokenizer.json"
    orig_tok = tok_file.read_bytes()
    tok_file.write_bytes(orig_tok + b" ")
    with pytest.raises(ManifestError, match="size mismatch|sha256 mismatch"):
        OnnxGuardBackend(model_dir=model_dir, manifest=manifest)
    tok_file.write_bytes(orig_tok)

    # Missing file fails closed.
    tok_file.unlink()
    with pytest.raises(ManifestError, match="missing required model file"):
        OnnxGuardBackend(model_dir=model_dir, manifest=manifest)
    tok_file.write_bytes(orig_tok)

    # Symlink escaping model_dir fails closed.
    outside = tmp_path / "outside.json"
    outside.write_bytes(orig_tok)
    tok_file.unlink()
    tok_file.symlink_to(outside)
    with pytest.raises(ManifestError, match="escapes model directory"):
        verify_model_dir(model_dir, manifest)

    # Unpinned 'main' revision is rejected at manifest load time.
    bad_rev = json.loads(manifest_path.read_text(encoding="utf-8"))
    bad_rev["hf_revision"] = "main"
    bad_rev_path = tmp_path / "bad-rev.manifest.json"
    bad_rev_path.write_text(json.dumps(bad_rev), encoding="utf-8")
    with pytest.raises(ManifestError, match="invalid manifest schema"):
        load_manifest(bad_rev_path)


def test_app_wiring_fails_closed_503_on_missing_or_tampered_model_without_echo(
    tmp_path: Path,
) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    canary = "CANARY_SECRET_ONNX_503"

    # Missing model directory -> /healthz 503 and /v1/classify 503, no payload echo.
    logs = io.StringIO()
    app = create_app(
        backend_name="onnx",
        model_dir=tmp_path / "does-not-exist",
        manifest_path=manifest_path,
        log_stream=logs,
    )
    client = TestClient(app)
    health = client.get("/healthz")
    assert health.status_code == 503
    assert health.json()["ready"] is False
    assert health.json()["backend"] == "onnx"
    assert health.json()["status"] == "unavailable"

    resp = client.post("/v1/classify", json={"items": [{"id": "1", "text": canary}]})
    assert resp.status_code == 503
    assert resp.json() == {"error": "backend unavailable"}
    assert canary not in resp.text
    assert canary not in logs.getvalue()
    assert "backend_init_failed" in logs.getvalue()

    # Tampered model file -> also fails closed with 503.
    (model_dir / "model.onnx").write_bytes(b"corrupted-onnx-weights")
    logs_tamper = io.StringIO()
    app_tamper = create_app(
        backend_name="onnx",
        model_dir=model_dir,
        manifest_path=manifest_path,
        log_stream=logs_tamper,
    )
    client_tamper = TestClient(app_tamper)
    assert client_tamper.get("/healthz").status_code == 503
    assert (
        client_tamper.post(
            "/v1/classify", json={"items": [{"id": "1", "text": "hello"}]}
        ).status_code
        == 503
    )


def test_app_env_var_selection_and_invalid_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    monkeypatch.setenv("GUARD_BACKEND", "onnx")
    monkeypatch.setenv("GUARD_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("GUARD_MANIFEST_PATH", str(manifest_path))

    client = TestClient(create_app(log_stream=io.StringIO()))
    assert client.get("/healthz").status_code == 200
    assert client.get("/healthz").json()["backend"] == "onnx"

    monkeypatch.setenv("GUARD_BACKEND", "unsupported-backend")
    with pytest.raises(ValueError, match="GUARD_BACKEND"):
        create_app(log_stream=io.StringIO())

    # Default onnx selection without model_dir resolves the ProtectAI manifest and fails closed 503.
    monkeypatch.setenv("GUARD_BACKEND", "onnx")
    monkeypatch.delenv("GUARD_MODEL_DIR", raising=False)
    monkeypatch.delenv("GUARD_MANIFEST_PATH", raising=False)
    monkeypatch.delenv("GUARD_MODEL_ID", raising=False)
    default_client = TestClient(create_app(log_stream=io.StringIO()))
    default_health = default_client.get("/healthz")
    assert default_health.status_code == 503
    assert default_health.json()["backend"] == "onnx"
    assert (
        default_health.json()["model_id"]
        == "protectai-deberta-v3-base-prompt-injection-v2"
    )
    assert default_health.json()["ready"] is False


def test_runtime_inference_error_returns_503_without_payload_echo(tmp_path: Path) -> None:
    model_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    backend = OnnxGuardBackend(model_dir=model_dir, manifest_path=manifest_path)

    def _boom(_items: list[ClassifyItem]) -> list[Any]:
        raise OnnxBackendError("onnx inference failed")

    backend._classify_sync = _boom  # type: ignore[method-assign]
    logs = io.StringIO()
    client = TestClient(create_app(backend=backend, log_stream=logs))

    canary = "CANARY_INFERENCE_FAILURE_TEXT"
    resp = client.post("/v1/classify", json={"items": [{"id": "1", "text": canary}]})
    assert resp.status_code == 503
    assert resp.json() == {"error": "backend unavailable"}
    assert canary not in resp.text
    assert canary not in logs.getvalue()
    assert "classify_failed" in logs.getvalue()


def test_shipped_baseline_manifests_are_strict_and_valid() -> None:
    manifests_dir = default_manifests_dir()

    protectai_path = manifests_dir / "protectai-deberta-v3-base-prompt-injection-v2.manifest.json"
    protectai = load_manifest(protectai_path)
    assert protectai.id == "protectai-deberta-v3-base-prompt-injection-v2"
    assert protectai.hf_repo == "protectai/deberta-v3-base-prompt-injection-v2"
    assert len(protectai.hf_revision) == 40
    assert protectai.license == "Apache-2.0"
    assert protectai.gated is False
    assert protectai.max_tokens == 512
    assert protectai.label_map == {"0": "benign", "1": "prompt_injection"}
    ensure_manifest_pinned(protectai)

    llama_path = manifests_dir / "llama-prompt-guard-2-22m.manifest.json"
    llama = load_manifest(llama_path)
    assert llama.id == "llama-prompt-guard-2-22m"
    assert llama.hf_repo == "meta-llama/Llama-Prompt-Guard-2-22M"
    assert len(llama.hf_revision) == 40
    assert llama.gated is True
    assert llama.license == "Llama-4-Community"
    assert "Built with Llama" in llama.attribution
    assert llama.max_tokens == 512
    assert llama.label_map == {"0": "benign", "1": "prompt_injection"}
    # Gated profile must fail closed until the operator exports and pins checksums.
    with pytest.raises(ManifestError, match="unpinned sha256"):
        ensure_manifest_pinned(llama)


def test_fetch_model_downloads_verifies_writes_license_notice_and_rejects_tamper(
    tmp_path: Path,
) -> None:
    source_dir, manifest_path = _create_synthetic_bundle(tmp_path / "src")
    manifest = load_manifest(manifest_path)

    remote_blobs = {
        f"https://huggingface.co/{manifest.hf_repo}/resolve/{manifest.hf_revision}/{entry.remote_path}": (
            source_dir / entry.path
        ).read_bytes()
        for entry in manifest.files
    }
    seen_urls: list[str] = []

    def _fake_download(url: str, dest: Path, token: str | None) -> tuple[str, int]:
        seen_urls.append(url)
        blob = remote_blobs[url]
        dest.write_bytes(blob)
        return hashlib.sha256(blob).hexdigest(), len(blob)

    target_dir = tmp_path / "fetched"
    verified_sha = fetch_model_mod.fetch_model(
        manifest=manifest,
        target_dir=target_dir,
        download_fn=_fake_download,
    )
    assert verified_sha == sha256_file(source_dir / "model.onnx")
    assert len(seen_urls) == len(manifest.files)
    assert (target_dir / "NOTICE").is_file()
    assert (target_dir / "LICENSE").is_file()
    assert manifest.attribution in (target_dir / "NOTICE").read_text(encoding="utf-8")

    # Offline --verify succeeds via CLI entrypoint without network.
    rc = fetch_model_mod.main(
        ["--manifest", str(manifest_path), "--target-dir", str(target_dir), "--verify"]
    )
    assert rc == 0

    # Re-running fetch without --force skips already verified files (0 downloads).
    seen_urls.clear()
    fetch_model_mod.fetch_model(
        manifest=manifest,
        target_dir=target_dir,
        download_fn=_fake_download,
    )
    assert seen_urls == []

    # Tampering causes offline --verify to fail non-zero.
    (target_dir / "config.json").write_text('{"pad_token_id": 99}', encoding="utf-8")
    rc_bad = fetch_model_mod.main(
        ["--manifest", str(manifest_path), "--target-dir", str(target_dir), "--verify"]
    )
    assert rc_bad == 1

    # Tampered remote payload is rejected and leaves no partial/corrupt file behind.
    corrupt_target = tmp_path / "corrupt"

    def _corrupt_download(url: str, dest: Path, token: str | None) -> tuple[str, int]:
        blob = b"tampered-bytes"
        dest.write_bytes(blob)
        return hashlib.sha256(blob).hexdigest(), len(blob)

    with pytest.raises(ManifestError, match="size mismatch|sha256 mismatch"):
        fetch_model_mod.fetch_model(
            manifest=manifest,
            target_dir=corrupt_target,
            download_fn=_corrupt_download,
        )
    assert not (corrupt_target / "model.onnx").exists()
    assert list(corrupt_target.glob("*.part")) == []


def test_fetch_model_preserves_manifest_declared_notice(tmp_path: Path) -> None:
    source_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    notice_file = source_dir / "NOTICE"
    upstream_notice = "Upstream attribution notice.\n"
    notice_file.write_text(upstream_notice, encoding="utf-8")

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_data["notice"] = "Manifest notice should not overwrite upstream NOTICE.\n"
    manifest_data["files"].append(
        {
            "path": "NOTICE",
            "sha256": sha256_file(notice_file),
            "size_bytes": notice_file.stat().st_size,
        }
    )
    manifest_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")
    manifest = load_manifest(manifest_path)

    remote_blobs = {
        f"https://huggingface.co/{manifest.hf_repo}/resolve/{manifest.hf_revision}/{entry.remote_path}": (
            source_dir / entry.path
        ).read_bytes()
        for entry in manifest.files
    }

    def _fake_download(url: str, dest: Path, token: str | None) -> tuple[str, int]:
        blob = remote_blobs[url]
        dest.write_bytes(blob)
        return hashlib.sha256(blob).hexdigest(), len(blob)

    target_dir = tmp_path / "fetched-with-notice"
    fetch_model_mod.fetch_model(
        manifest=manifest,
        target_dir=target_dir,
        download_fn=_fake_download,
    )
    assert (target_dir / "NOTICE").read_text(encoding="utf-8") == upstream_notice
    verify_model_dir(target_dir, manifest)


def test_fetch_model_preserves_existing_undeclared_notice(tmp_path: Path) -> None:
    source_dir, manifest_path = _create_synthetic_bundle(tmp_path)
    manifest = load_manifest(manifest_path)
    remote_blobs = {
        f"https://huggingface.co/{manifest.hf_repo}/resolve/{manifest.hf_revision}/{entry.remote_path}": (
            source_dir / entry.path
        ).read_bytes()
        for entry in manifest.files
    }

    def _fake_download(url: str, dest: Path, token: str | None) -> tuple[str, int]:
        blob = remote_blobs[url]
        dest.write_bytes(blob)
        return hashlib.sha256(blob).hexdigest(), len(blob)

    target_dir = tmp_path / "fetched-existing-notice"
    target_dir.mkdir()
    existing_notice = "Operator-supplied upstream notice.\n"
    (target_dir / "NOTICE").write_text(existing_notice, encoding="utf-8")

    fetch_model_mod.fetch_model(
        manifest=manifest,
        target_dir=target_dir,
        download_fn=_fake_download,
    )
    assert (target_dir / "NOTICE").read_text(encoding="utf-8") == existing_notice


def test_redirect_handler_strips_authorization_across_origins() -> None:
    import urllib.request

    handler = fetch_model_mod._OriginBoundRedirectHandler()
    req = urllib.request.Request(
        "https://huggingface.co/org/repo/resolve/abc/model.onnx",
        headers={"User-Agent": "test", "Authorization": "Bearer hf_secret"},
    )

    same_origin = handler.redirect_request(
        req, None, 302, "Found", {}, "https://huggingface.co/org/repo/other.onnx"
    )
    assert same_origin is not None
    assert same_origin.get_header("Authorization") == "Bearer hf_secret"

    for cross_origin_url in (
        "https://cdn.example.invalid/org/repo/model.onnx",
        "http://huggingface.co/org/repo/model.onnx",
        "https://huggingface.co:8443/org/repo/model.onnx",
    ):
        redirected = handler.redirect_request(req, None, 302, "Found", {}, cross_origin_url)
        assert redirected is not None
        assert redirected.get_header("Authorization") is None
        assert redirected.get_header("User-agent") == "test"


def test_fetch_model_gated_requires_token(tmp_path: Path) -> None:
    source_dir, manifest_path = _create_synthetic_bundle(
        tmp_path / "gated-src",
        model_id="gated-synth-v1",
        gated=True,
    )
    manifest = load_manifest(manifest_path)

    with pytest.raises(ManifestError, match="HF_TOKEN"):
        fetch_model_mod.fetch_model(
            manifest=manifest,
            target_dir=tmp_path / "gated-out",
            hf_token=None,
        )

    seen_tokens: list[str | None] = []
    remote_blobs = {
        f"https://huggingface.co/{manifest.hf_repo}/resolve/{manifest.hf_revision}/{entry.remote_path}": (
            source_dir / entry.path
        ).read_bytes()
        for entry in manifest.files
    }

    def _authed_download(url: str, dest: Path, token: str | None) -> tuple[str, int]:
        seen_tokens.append(token)
        blob = remote_blobs[url]
        dest.write_bytes(blob)
        return hashlib.sha256(blob).hexdigest(), len(blob)

    fetch_model_mod.fetch_model(
        manifest=manifest,
        target_dir=tmp_path / "gated-out",
        hf_token="hf_test_token",
        download_fn=_authed_download,
    )
    assert seen_tokens == ["hf_test_token"] * len(manifest.files)
