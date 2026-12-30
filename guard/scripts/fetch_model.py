#!/usr/bin/env python3
"""Explicit operator tool to download and verify pinned ONNX guard models."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import hashlib
import hmac
import os
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

_GUARD_ROOT = Path(__file__).resolve().parent.parent
if str(_GUARD_ROOT) not in sys.path:
    sys.path.insert(0, str(_GUARD_ROOT))

from app.manifest import (  # noqa: E402
    ManifestError,
    ManifestFile,
    ModelManifest,
    ensure_manifest_pinned,
    find_manifest,
    load_manifest,
    sha256_file,
    verify_model_dir,
)

DEFAULT_MODEL_ID = "protectai-deberta-v3-base-prompt-injection-v2"
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 60

DownloadFn = Callable[[str, Path, str | None], tuple[str, int]]


def _url_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, (parsed.hostname or "").lower(), port


class _OriginBoundRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drop Authorization when a redirect leaves the original origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_request is None:
            return None
        if _url_origin(req.full_url) != _url_origin(new_request.full_url):
            for mapping in (new_request.headers, new_request.unredirected_hdrs):
                for key in list(mapping):
                    if key.lower() == "authorization":
                        del mapping[key]
        return new_request


def build_hf_resolve_url(manifest: ModelManifest, entry: ManifestFile) -> str:
    encoded_path = urllib.parse.quote(entry.remote_path, safe="/")
    return (
        f"https://huggingface.co/{manifest.hf_repo}"
        f"/resolve/{manifest.hf_revision}/{encoded_path}"
    )


def _download_url_to_file(
    url: str,
    dest_path: Path,
    hf_token: str | None,
    *,
    timeout: int = _DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str, int]:
    headers = {"User-Agent": "seekwright-guard-fetch/0.1"}
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"

    request = urllib.request.Request(url, headers=headers)
    digest = hashlib.sha256()
    total_bytes = 0

    opener = urllib.request.build_opener(_OriginBoundRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            with dest_path.open("wb") as handle:
                while True:
                    chunk = response.read(_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    total_bytes += len(chunk)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ManifestError(
                f"download unauthorized (HTTP {exc.code}); accept the model license "
                "on Hugging Face and export HF_TOKEN"
            ) from exc
        raise ManifestError(f"download failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ManifestError(f"network error during download: {exc.reason}") from exc

    return digest.hexdigest(), total_bytes


def _write_license_and_notice(target_dir: Path, manifest: ModelManifest) -> None:
    # Preserve a manifest-declared or previously fetched upstream NOTICE.
    has_manifest_notice = any(entry.path == "NOTICE" for entry in manifest.files)
    notice_path = target_dir / "NOTICE"
    if not has_manifest_notice and not notice_path.exists():
        notice_body = manifest.notice
        if not notice_body:
            lines = [
                manifest.attribution,
                f"License: {manifest.license}",
                f"Source: https://huggingface.co/{manifest.hf_repo}",
                f"Pinned revision: {manifest.hf_revision}",
            ]
            if manifest.license_url:
                lines.append(f"License URL: {manifest.license_url}")
            notice_body = "\n".join(lines) + "\n"
        notice_path.write_text(notice_body, encoding="utf-8")

    # Only synthesize LICENSE if the manifest did not already verify an upstream LICENSE file.
    has_manifest_license = any(entry.path == "LICENSE" for entry in manifest.files)
    license_path = target_dir / "LICENSE"
    if not has_manifest_license and not license_path.exists():
        lines = [
            f"Model: {manifest.id}",
            f"License: {manifest.license}",
            f"Attribution: {manifest.attribution}",
        ]
        if manifest.license_url:
            lines.append(f"License URL: {manifest.license_url}")
        license_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _file_matches(path: Path, entry: ManifestFile) -> bool:
    if not path.is_file():
        return False
    if entry.size_bytes is not None and path.stat().st_size != entry.size_bytes:
        return False
    return hmac.compare_digest(sha256_file(path), entry.sha256)


def fetch_model(
    *,
    manifest: ModelManifest,
    target_dir: Path,
    verify_only: bool = False,
    hf_token: str | None = None,
    force: bool = False,
    download_fn: DownloadFn | None = None,
) -> str:
    ensure_manifest_pinned(manifest)

    if verify_only:
        return verify_model_dir(target_dir, manifest)

    local_export_entries = [e for e in manifest.files if e.source == "local_export"]
    for entry in local_export_entries:
        existing = target_dir / entry.path
        if not _file_matches(existing, entry):
            hint = f" {manifest.notes}" if manifest.notes else ""
            raise ManifestError(
                f"file '{entry.path}' requires local operator export before verification.{hint}"
            )

    if manifest.gated and not hf_token:
        license_hint = f" ({manifest.license_url})" if manifest.license_url else ""
        raise ManifestError(
            f"model '{manifest.id}' is gated under {manifest.license}{license_hint}; "
            "accept the license on Hugging Face and provide a token via HF_TOKEN"
        )

    target_dir.mkdir(parents=True, exist_ok=True)
    root = target_dir.resolve()
    downloader = download_fn if download_fn is not None else _download_url_to_file

    for entry in manifest.files:
        if entry.source == "local_export":
            continue

        dest = (root / entry.path).resolve()
        try:
            dest.relative_to(root)
        except ValueError as exc:
            raise ManifestError(f"manifest path escapes target_dir: {entry.path}") from exc

        if not force and _file_matches(dest, entry):
            continue

        dest.parent.mkdir(parents=True, exist_ok=True)
        url = build_hf_resolve_url(manifest, entry)
        fd, tmp_name = tempfile.mkstemp(prefix=".fetch-", suffix=".part", dir=dest.parent)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            actual_sha, actual_size = downloader(url, tmp_path, hf_token)
            if entry.size_bytes is not None and actual_size != entry.size_bytes:
                raise ManifestError(
                    f"size mismatch for '{entry.path}': expected {entry.size_bytes}, got {actual_size}"
                )
            if not hmac.compare_digest(actual_sha, entry.sha256):
                raise ManifestError(f"sha256 mismatch for downloaded file '{entry.path}'")
            os.replace(tmp_path, dest)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    _write_license_and_notice(root, manifest)
    return verify_model_dir(root, manifest)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download and verify a pinned ONNX guard model from Hugging Face."
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--manifest",
        type=Path,
        help="Path to a model .manifest.json file.",
    )
    source_group.add_argument(
        "--model-id",
        default=DEFAULT_MODEL_ID,
        help=f"Model ID under guard/models/ (default: {DEFAULT_MODEL_ID}).",
    )
    parser.add_argument(
        "--target-dir",
        type=Path,
        required=True,
        help="Host directory to populate or verify (mounted read-only at /models/<id>).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify local files against the manifest without making network requests.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download files even if they already exist with matching SHA-256.",
    )
    parser.add_argument(
        "--hf-token-env",
        default="HF_TOKEN",
        help="Environment variable holding a Hugging Face token for gated models (default: HF_TOKEN).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        manifest_path = (
            args.manifest if args.manifest is not None else find_manifest(args.model_id)
        )
        manifest = load_manifest(manifest_path)
        token = os.environ.get(args.hf_token_env, "").strip() or None
        model_sha = fetch_model(
            manifest=manifest,
            target_dir=args.target_dir,
            verify_only=args.verify,
            hf_token=token,
            force=args.force,
        )
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    action = "verified" if args.verify else "fetched and verified"
    print(f"ok: {action} {manifest.id} (model.onnx sha256={model_sha}) in {args.target_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
