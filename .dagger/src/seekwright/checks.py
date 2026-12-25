"""Pure-Python CI helpers for seekwright (stdlib-only, testable without dagger)."""

from __future__ import annotations

import json
import re
from pathlib import Path

OCAML_BUILDER_IMAGE = (
    "docker.io/ocaml/opam:debian-13-ocaml-5.3"
    "@sha256:cafa9d27c295a906f8352bda7f585dbc78b2f762914fdaa3f8584030c6a8004d"
)
TRIVY_IMAGE = (
    "docker.io/aquasec/trivy:0.77.0"
    "@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
)

OPAM_CACHE_VOLUME = "seekwright-opam-debian13-ocaml53"
TRIVY_CACHE_VOLUME = "seekwright-trivy-cache"

TRIVY_SCAN_FLAGS: tuple[str, ...] = (
    "--scanners",
    "vuln,secret",
    "--severity",
    "HIGH,CRITICAL",
    "--ignore-unfixed",
    "--no-progress",
    "--exit-code",
    "1",
    "--cache-dir",
    "/root/.cache/trivy",
)

VERSION_PARITY_FILES: tuple[str, ...] = (
    ".release-please-manifest.json",
    "dune-project",
    "mcp-caps.opam",
    "mcp-caps.opam.template",
    "mcp-caps.opam.locked",
    "seekwright.opam",
    "seekwright.opam.template",
    "seekwright.opam.locked",
    "deploy/compose/.env.example",
    "deploy/compose/compose.yaml",
    "docs/reference-config.md",
)

_DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
_WOODPECKER_IMAGE_RE = re.compile(r"^\s*(?:-\s+)?image:\s*([^\s#]+)", re.MULTILINE)
_HARDCODED_FORGEJO_HOST_RE = re.compile(
    r"^[ \t]*(?:-\s+)?FORGEJO_HOST:[ \t]*['\"]?https?://",
    re.MULTILINE | re.IGNORECASE,
)
_PRIVATE_IMAGE_HOST_MARKERS: tuple[str, ...] = (
    ".selfhosted",
    ".local",
    ".internal",
    ".lan",
    "localhost",
)
_PUBLIC_REGISTRY_PREFIXES: tuple[str, ...] = (
    "docker.io/",
    "registry.dagger.io/",
    "ghcr.io/",
    "quay.io/",
    "gcr.io/",
    "mcr.microsoft.com/",
)
_CI_PRIVATE_ENDPOINT_MARKERS: tuple[str, ...] = (
    ".svc.cluster.local",
    ".selfhosted",
    "tcp://",
)


def is_digest_pinned(image_ref: str) -> bool:
    """Return True if an OCI image reference ends with an immutable @sha256 digest."""
    return bool(_DIGEST_RE.search(image_ref.strip()))


def is_public_image(image_ref: str) -> bool:
    """Return True if an OCI image reference points to a public upstream registry."""
    ref = image_ref.strip()
    if not ref:
        return False
    ref_lower = ref.lower()
    first_seg, sep, _ = ref_lower.partition("/")
    if not sep:
        # In an unscoped reference a colon starts the tag, not a registry port.
        first_seg = first_seg.split("@", 1)[0].split(":", 1)[0]
    if any(marker in first_seg for marker in _PRIVATE_IMAGE_HOST_MARKERS):
        return False
    if sep and any(ref_lower.startswith(prefix) for prefix in _PUBLIC_REGISTRY_PREFIXES):
        return True
    return "." not in first_seg and ":" not in first_seg


def check_version_parity_from_texts(texts: dict[str, str]) -> str:
    """Verify release version lockstep across all manifests and config examples.

    Mirrors the release-please version-parity contract exactly.
    Returns the verified version string or raises ValueError with all mismatches.
    """
    manifest_raw = texts.get(".release-please-manifest.json")
    if manifest_raw is None:
        raise ValueError("Version parity failed:\n.release-please-manifest.json: file missing")

    try:
        manifest = json.loads(manifest_raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Version parity failed:\n.release-please-manifest.json: invalid JSON ({exc})") from exc

    v = manifest.get(".") if isinstance(manifest, dict) else None
    if not isinstance(v, str) or not v.strip():
        raise ValueError("Version parity failed:\n.release-please-manifest.json: missing non-empty '.' version")

    ev = re.escape(v)
    checks: list[tuple[str, str, int]] = [
        ("dune-project", rf"^\(version {ev}\)$", 1),
        ("mcp-caps.opam", rf'^version: "{ev}"$', 1),
        ("mcp-caps.opam.template", rf'^version: "{ev}"$', 1),
        ("mcp-caps.opam.locked", rf'^version: "{ev}"$', 1),
        ("seekwright.opam", rf'^version: "{ev}"$', 1),
        ("seekwright.opam.template", rf'^version: "{ev}"$', 1),
        ("seekwright.opam.locked", rf'^version: "{ev}"$', 1),
        ("seekwright.opam.locked", rf'^  "mcp-caps" \{{= "{ev}"\}}$', 1),
        ("deploy/compose/.env.example", rf"^SEEKWRIGHT_TAG={ev}$", 1),
        ("deploy/compose/compose.yaml", rf"\$\{{SEEKWRIGHT_TAG:-{ev}\}}", 3),
        ("docs/reference-config.md", rf'^user_agent = "seekwright/{ev} ', 1),
    ]

    errors: list[str] = []
    for rel_path, pattern, expected_count in checks:
        text = texts.get(rel_path)
        if text is None:
            errors.append(f"{rel_path}: file missing")
            continue
        hits = re.findall(pattern, text, re.MULTILINE)
        if len(hits) != expected_count:
            errors.append(
                f"{rel_path}: expected {expected_count} match(es) for {pattern!r}, found {len(hits)}"
            )

    if errors:
        raise ValueError("Version parity failed:\n" + "\n".join(errors))
    return v


def check_version_parity(root: Path) -> str:
    """Read all version-pinned files from ``root`` and verify lockstep parity."""
    texts: dict[str, str] = {}
    for rel_path in VERSION_PARITY_FILES:
        file_path = root / rel_path
        if file_path.is_file():
            texts[rel_path] = file_path.read_text(encoding="utf-8")
    return check_version_parity_from_texts(texts)


def extract_woodpecker_images(yaml_text: str) -> list[str]:
    """Extract all `image:` references from a Woodpecker YAML file."""
    return [m.group(1).strip("'\"") for m in _WOODPECKER_IMAGE_RE.finditer(yaml_text)]


def check_digest_pins_from_texts(
    woodpecker_files: dict[str, str],
    dagger_images: dict[str, str],
    dagger_json_text: str | None = None,
) -> list[str]:
    """Check that all Woodpecker and Dagger image references are digest-pinned.

    Also enforces public-mirror hygiene: `.woodpecker/ci.yaml`, `.dagger/`, and
    `dagger.json` must not reference private internal registries, hosts, or
    external private Dagger modules.
    """
    errors: list[str] = []

    for rel_path, content in sorted(woodpecker_files.items()):
        images = extract_woodpecker_images(content)
        if not images:
            errors.append(f"{rel_path}: no image references found")
        for img in images:
            if not is_digest_pinned(img):
                errors.append(f"{rel_path}: image is not @sha256 digest-pinned: {img}")
            if rel_path.endswith("/ci.yaml") or rel_path == "ci.yaml":
                if not is_public_image(img):
                    errors.append(f"{rel_path}: public CI workflow must not use private image: {img}")
        if rel_path.endswith("/ci.yaml") or rel_path == "ci.yaml":
            content_lower = content.lower()
            for marker in _CI_PRIVATE_ENDPOINT_MARKERS:
                if marker in content_lower:
                    errors.append(f"{rel_path}: public CI workflow must not hardcode internal endpoint {marker!r}")
        if rel_path.endswith("/release-please.yaml") or rel_path == "release-please.yaml":
            if _HARDCODED_FORGEJO_HOST_RE.search(content):
                errors.append(
                    f"{rel_path}: FORGEJO_HOST must not be a hardcoded http(s):// URL "
                    "(use ${CI_FORGE_URL} or a secret)"
                )

    for name, img in sorted(dagger_images.items()):
        if not is_digest_pinned(img):
            errors.append(f"dagger image {name}: not @sha256 digest-pinned: {img}")
        if not is_public_image(img):
            errors.append(f"dagger image {name}: must be a public upstream image: {img}")

    if dagger_json_text is not None:
        try:
            cfg = json.loads(dagger_json_text)
        except json.JSONDecodeError as exc:
            errors.append(f"dagger.json: invalid JSON ({exc})")
        else:
            deps = cfg.get("dependencies")
            if deps:
                errors.append(f"dagger.json: must be self-contained with no external dependencies, found {deps!r}")

    return errors


def check_digest_pins(root: Path) -> list[str]:
    """Validate digest pins and public-mirror hygiene on disk under ``root``."""
    wp_dir = root / ".woodpecker"
    woodpecker_files: dict[str, str] = {}
    if wp_dir.is_dir():
        for path in sorted(wp_dir.glob("*.yaml")):
            rel = path.relative_to(root).as_posix()
            woodpecker_files[rel] = path.read_text(encoding="utf-8")

    dagger_json_path = root / "dagger.json"
    dagger_json_text = dagger_json_path.read_text(encoding="utf-8") if dagger_json_path.is_file() else None

    return check_digest_pins_from_texts(
        woodpecker_files=woodpecker_files,
        dagger_images={
            "OCAML_BUILDER_IMAGE": OCAML_BUILDER_IMAGE,
            "TRIVY_IMAGE": TRIVY_IMAGE,
        },
        dagger_json_text=dagger_json_text,
    )


def format_exec_error(
    label: str,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    max_lines: int = 80,
) -> str:
    """Format a bounded, actionable failure summary from a Dagger ExecError."""
    parts = [f"{label} failed (exit {exit_code})"]

    def _tail(text: str) -> str:
        lines = [line for line in text.splitlines() if line.strip()]
        if len(lines) > max_lines:
            omitted = len(lines) - max_lines
            return f"... ({omitted} earlier lines omitted)\n" + "\n".join(lines[-max_lines:])
        return "\n".join(lines)

    stderr_tail = _tail(stderr)
    if stderr_tail:
        parts.append("--- stderr tail ---\n" + stderr_tail)

    stdout_tail = _tail(stdout)
    if stdout_tail:
        parts.append("--- stdout tail ---\n" + stdout_tail)

    return "\n".join(parts)
