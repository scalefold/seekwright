# seekwright-guard

Prompt-injection classification sidecar for seekwright. Model weights are never
committed to git or baked into the container image.

## Backends and environment variables

| Variable | Default | Purpose |
|---|---|---|
| `GUARD_BACKEND` | `mock` | Backend implementation: `mock` (deterministic test/CI default) or `onnx` (ONNX Runtime CPU). |
| `GUARD_MODEL_ID` | `mock-prompt-guard-v1` (`mock`) / `protectai-deberta-v3-base-prompt-injection-v2` (`onnx`) | Model identifier; resolves `models/<id>.manifest.json` when `GUARD_MANIFEST_PATH` is unset. |
| `GUARD_MODEL_DIR` | `/models/<GUARD_MODEL_ID>` | Directory containing verified `model.onnx` and `tokenizer.json`. |
| `GUARD_MANIFEST_PATH` | `models/<GUARD_MODEL_ID>.manifest.json` | Explicit path to a pinned model manifest JSON. |
| `GUARD_ONNX_INTRA_OP_THREADS` | unset | Optional ONNX Runtime intra-op CPU thread limit. |
| `GUARD_ONNX_INTER_OP_THREADS` | unset | Optional ONNX Runtime inter-op CPU thread limit. |
| `GUARD_MAX_INFLIGHT` | `8` | Maximum concurrent `/v1/classify` requests before returning `429`. |
| `GUARD_MAX_BATCH_SIZE` | `32` | Maximum items per `/v1/classify` request. |
| `GUARD_MAX_ITEM_CHARS` | `8000` | Maximum characters per item text. |
| `SEEKWRIGHT_GUARD_API_KEY` | unset | Optional Bearer token required on `/v1/*` routes (`/healthz` stays unauthenticated). |

When `GUARD_BACKEND=onnx`, startup verifies every file listed in the pinned
manifest against its SHA-256 digest before loading the tokenizer or ONNX graph.
No network requests happen at startup. Missing or tampered files fail closed:
`/healthz` and `/v1/classify` return `503`.

## Downloading and verifying the default model

The default ungated Apache-2.0 profile is
`models/protectai-deberta-v3-base-prompt-injection-v2.manifest.json`.

Download and verify into a host directory:

```bash
python3 guard/scripts/fetch_model.py \
  --model-id protectai-deberta-v3-base-prompt-injection-v2 \
  --target-dir /var/lib/seekwright-guard/models/protectai-deberta-v3-base-prompt-injection-v2
```

Verify an existing directory offline (no network access):

```bash
python3 guard/scripts/fetch_model.py \
  --model-id protectai-deberta-v3-base-prompt-injection-v2 \
  --target-dir /var/lib/seekwright-guard/models/protectai-deberta-v3-base-prompt-injection-v2 \
  --verify
```

Mount the verified directory read-only into the container:

```bash
docker run --rm -p 127.0.0.1:8080:8080 \
  -e GUARD_BACKEND=onnx \
  -v /var/lib/seekwright-guard/models:/models:ro \
  seekwright-guard:local
```

## Optional gated profile: Llama Prompt Guard 2 22M

`models/llama-prompt-guard-2-22m.manifest.json` pins upstream revision
`11614a155199674a0a95e6602d6ab0417b790ed0` of
`meta-llama/Llama-Prompt-Guard-2-22M` under the Llama 4 Community License.
Upstream gates access behind license acceptance and publishes PyTorch weights
rather than an ONNX graph, so the profile intentionally fails closed until an
operator completes local export and pins the resulting checksums:

1. Accept the Llama 4 Community License on Hugging Face and export `HF_TOKEN`.
2. Export `model.onnx` locally from revision
   `11614a155199674a0a95e6602d6ab0417b790ed0` (for example with
   `optimum-cli export onnx --model meta-llama/Llama-Prompt-Guard-2-22M --task text-classification`).
3. Copy `models/llama-prompt-guard-2-22m.manifest.json`, replace the
   `UNPINNED_*` values with the exact `sha256sum` outputs for `model.onnx`,
   `tokenizer.json`, and `config.json`, and retain the `LICENSE` and `NOTICE`
   attribution files.
4. Verify offline with:

```bash
python3 guard/scripts/fetch_model.py \
  --manifest /path/to/llama-prompt-guard-2-22m.manifest.json \
  --target-dir /var/lib/seekwright-guard/models/llama-prompt-guard-2-22m \
  --verify
```

5. Start the service with `GUARD_BACKEND=onnx`,
   `GUARD_MANIFEST_PATH=/path/to/llama-prompt-guard-2-22m.manifest.json`, and
   `GUARD_MODEL_DIR=/models/llama-prompt-guard-2-22m`.

## Offline calibration and evaluation harness

`guard/eval/` provides an offline evaluation CLI for sweeping score thresholds
and chunking parameters (`--chunk-chars`, `--overlap`, `--max-chunks`,
defaulting to `1600`/`200`/`32` with head+tail capping and conservative OR
aggregation across chunks).

Run a hermetic check against the committed synthetic fixtures using the mock
backend:

```bash
python3 -m guard.eval \
  --backend mock \
  --fixtures guard/eval/fixtures.jsonl
```

Evaluate a locally verified ONNX model directory (no network access):

```bash
python3 -m guard.eval \
  --backend onnx \
  --model-id protectai-deberta-v3-base-prompt-injection-v2 \
  --model-dir /var/lib/seekwright-guard/models/protectai-deberta-v3-base-prompt-injection-v2 \
  --fixtures guard/eval/fixtures.jsonl \
  --format json
```

Replay local seekwright `[fetch] capture_dir` JSON records (directory or
`.jsonl`) to measure flag rates or false-positive rates on your own captured
pages:

```bash
python3 -m guard.eval \
  --backend onnx \
  --model-id protectai-deberta-v3-base-prompt-injection-v2 \
  --model-dir /var/lib/seekwright-guard/models/protectai-deberta-v3-base-prompt-injection-v2 \
  --capture-dir /var/lib/seekwright/corpus \
  --capture-label benign
```
