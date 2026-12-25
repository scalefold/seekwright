"""Self-contained Dagger CI pipeline for scalefold/seekwright."""

from __future__ import annotations

from typing import Annotated

import dagger
from dagger import DefaultPath, Ignore, dag, function, object_type

from .checks import (
    OCAML_BUILDER_IMAGE,
    OPAM_CACHE_VOLUME,
    TRIVY_CACHE_VOLUME,
    TRIVY_IMAGE,
    TRIVY_SCAN_FLAGS,
    VERSION_PARITY_FILES,
    check_digest_pins_from_texts,
    check_version_parity_from_texts,
    format_exec_error,
)

SOURCE_IGNORES: list[str] = [
    ".git",
    "_build",
    "site/dist",
    ".dagger/.venv",
    ".dagger/sdk",
    "__pycache__",
    "**/__pycache__",
    "*.pyc",
    "**/*.pyc",
]

OCAML_TEST_AND_BUILD_SCRIPT = r"""set -euo pipefail

OPAM_CACHE_DIR="${SEEKWRIGHT_OPAM_CACHE_DIR:-/opam-cache}"
OPAM_IMAGE_DIR="${SEEKWRIGHT_OPAM_IMAGE_DIR:-/home/opam/.opam}"
if [ ! -f "${OPAM_CACHE_DIR}/config" ] || [ ! -f "${OPAM_CACHE_DIR}/.scalefold-seeded" ]; then
  rm -rf "${OPAM_CACHE_DIR:?}"/* "${OPAM_CACHE_DIR}"/.[!.]* "${OPAM_CACHE_DIR}"/..?* 2>/dev/null || true
  cp -a "${OPAM_IMAGE_DIR}/." "${OPAM_CACHE_DIR}/"
  touch "${OPAM_CACHE_DIR}/.scalefold-seeded"
fi
export OPAMROOT="${OPAM_CACHE_DIR}"
export OPAMYES=1
export OPAMCOLOR=never

if [ ! -f "${OPAM_CACHE_DIR}/.scalefold-repo-ready" ]; then
  opam repository set-url default https://opam.ocaml.org
  opam update
  touch "${OPAM_CACHE_DIR}/.scalefold-repo-ready"
fi

if ! opam install --yes --deps-only --with-test --with-doc . ; then
  opam update
  opam install --yes --deps-only --with-test --with-doc .
fi

OCAMLFORMAT_VER="$(sed -n 's/^version[[:space:]]*=[[:space:]]*//p' .ocamlformat | head -n 1)"
OCAMLFORMAT_VER="${OCAMLFORMAT_VER:-0.29.0}"
if ! opam install --yes "ocamlformat.${OCAMLFORMAT_VER}" ; then
  opam update
  opam install --yes "ocamlformat.${OCAMLFORMAT_VER}"
fi

opam exec -- dune --version
opam exec -- dune build @fmt
opam exec -- dune build @install
opam exec -- dune runtest --force
opam exec -- dune build @doc

# Starter-pack doc links and CLI auth smoke
python3 -m py_compile skills/seekwright/scripts/seekwright.py
python3 - <<'PY'
import pathlib, re, sys

root = pathlib.Path(".")
docs = [
    root / "README.md",
    root / "AGENTS.md",
    root / "CONTRIBUTING.md",
    root / "SECURITY.md",
    *sorted(root.glob("docs/*.md")),
    *sorted(root.glob("docs/dev/*.md")),
    *sorted(root.glob("docs/dev/studies/*.md")),
    *sorted(root.glob("skills/*/SKILL.md")),
]
fence_re = re.compile(r"^\s*(`{3,}|~{3,})")
link_re = re.compile(
    r"(?<!`)(`+)(?!`)[^\n]+?(?<!`)\1(?!`)|\[((?:`[^`\n]+`|[^\]`\n])+)\]\(([^)\s]+)\)"
)
missing = []
for doc in docs:
    lines = []
    fence = None
    for line in doc.read_text(encoding="utf-8").splitlines():
        m = fence_re.match(line)
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
                fence = m.group(1)
            else:
                lines.append(line)
        elif (
            m
            and m.group(1)[0] == fence[0]
            and len(m.group(1)) >= len(fence)
            and not line[m.end():].strip()
        ):
            fence = None
    text = "\n".join(lines)
    for m in link_re.finditer(text):
        target = m.group(3)
        if not target or target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        rel = target.split("#", 1)[0]
        if not rel or not (doc.parent / rel).exists():
            missing.append(f"{doc}: {target}")
if missing:
    print("Broken relative links:\n" + "\n".join(missing), file=sys.stderr)
    sys.exit(1)
PY

SEEKWRIGHT_CONFIG=/nonexistent/seekwright-ci.toml \
SEEKWRIGHT_API_KEY=ci-smoke-token \
  _build/install/default/bin/seekwright --http --port 18080 >/tmp/sw-ci.out 2>/tmp/sw-ci.err &
sw_pid=$!
trap 'kill "$sw_pid" 2>/dev/null || true; wait "$sw_pid" 2>/dev/null || true' EXIT

for _ in $(seq 1 50); do
  if curl -fsS http://127.0.0.1:18080/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

python3 skills/seekwright/scripts/seekwright.py health --server http://127.0.0.1:18080 --json | grep -q '"status": "ok"'

out=$(env -u SEEKWRIGHT_API_KEY python3 skills/seekwright/scripts/seekwright.py fetch http://127.0.0.1:18080/healthz --server http://127.0.0.1:18080 2>&1 || true)
echo "$out" | grep -q "HTTP 401"

out=$(SEEKWRIGHT_API_KEY=ci-smoke-token python3 skills/seekwright/scripts/seekwright.py fetch http://127.0.0.1:18080/healthz --server http://127.0.0.1:18080 2>&1 || true)
echo "$out" | grep -q "HTTP 400"

out=$(SEEKWRIGHT_API_KEY=ci-smoke-token _build/install/default/bin/seekwright fetch http://127.0.0.1:18080/healthz --server http://127.0.0.1:18080 2>&1 || true)
echo "$out" | grep -q "HTTP 400"

kill "$sw_pid" 2>/dev/null || true
wait "$sw_pid" 2>/dev/null || true
trap - EXIT

# Keyless --check and stdio MCP smoke
SEEKWRIGHT_CONFIG=/nonexistent/seekwright-ci.toml \
  _build/install/default/bin/seekwright --check
out=$(printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"ci","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | SEEKWRIGHT_CONFIG=/nonexistent/seekwright-ci.toml _build/install/default/bin/seekwright | tr -d '\r')
echo "$out" | grep -q '"serverInfo"'
for tool in search fetch answer; do
  echo "$out" | grep -q "\"name\":\"$tool\"" || { echo "missing tool $tool"; exit 1; }
done

# Static site build and version parity
python3 site/build.py --check
"""


@object_type
class Seekwright:
    """Dagger CI module for scalefold/seekwright."""

    async def _sync_step(self, label: str, ctr: dagger.Container) -> None:
        try:
            await ctr.sync()
        except dagger.ExecError as exc:
            raise RuntimeError(
                format_exec_error(
                    label=label,
                    exit_code=exc.exit_code,
                    stdout=exc.stdout or "",
                    stderr=exc.stderr or "",
                )
            ) from exc

    def _ocaml_base_container(self) -> dagger.Container:
        return (
            dag.container(platform=dagger.Platform("linux/amd64"))
            .from_(OCAML_BUILDER_IMAGE)
            .with_user("root")
            .with_exec(
                [
                    "sh",
                    "-eu",
                    "-c",
                    "apt-get update && apt-get install -y --no-install-recommends "
                    "ca-certificates curl git libgmp-dev m4 pkg-config python3 unzip "
                    "&& rm -rf /var/lib/apt/lists/*",
                ]
            )
        )

    @function
    async def check_versions(
        self,
        source: Annotated[
            dagger.Directory,
            DefaultPath("/"),
            Ignore(SOURCE_IGNORES),
        ],
    ) -> str:
        """Verify release version lockstep across all manifests and static site build."""
        texts: dict[str, str] = {}
        for rel_path in VERSION_PARITY_FILES:
            try:
                texts[rel_path] = await source.file(rel_path).contents()
            except Exception:
                continue

        version = check_version_parity_from_texts(texts)

        site_ctr = (
            self._ocaml_base_container()
            .with_mounted_directory("/src", source, owner="opam")
            .with_user("opam")
            .with_workdir("/src")
            .with_exec(["python3", "site/build.py", "--check"])
        )
        await self._sync_step("site/build.py --check", site_ctr)
        return f"check-versions ok: {version}"

    @function
    async def check_pins(
        self,
        source: Annotated[
            dagger.Directory,
            DefaultPath("/"),
            Ignore(SOURCE_IGNORES),
        ],
    ) -> str:
        """Verify all workflow and Dagger image references are digest-pinned and public-safe."""
        woodpecker_files: dict[str, str] = {}
        try:
            wp_entries = await source.directory(".woodpecker").entries()
        except Exception:
            wp_entries = []
        for entry in sorted(wp_entries):
            if entry.endswith(".yaml"):
                rel = f".woodpecker/{entry}"
                woodpecker_files[rel] = await source.file(rel).contents()

        try:
            dagger_json_text = await source.file("dagger.json").contents()
        except Exception:
            dagger_json_text = None

        errors = check_digest_pins_from_texts(
            woodpecker_files=woodpecker_files,
            dagger_images={
                "OCAML_BUILDER_IMAGE": OCAML_BUILDER_IMAGE,
                "TRIVY_IMAGE": TRIVY_IMAGE,
            },
            dagger_json_text=dagger_json_text,
        )
        if errors:
            raise ValueError("Digest pin check failed:\n" + "\n".join(errors))
        return "check-pins ok"

    async def _build_and_test_ocaml(self, source: dagger.Directory) -> None:
        opam_cache = dag.cache_volume(OPAM_CACHE_VOLUME)
        # Run as non-root `opam` so POSIX chmod 0o444/0o555 tests in test_usage.ml hold.
        ctr = (
            self._ocaml_base_container()
            .with_mounted_cache("/opam-cache", opam_cache, owner="opam")
            .with_mounted_directory("/src", source, owner="opam")
            .with_user("opam")
            .with_workdir("/src")
            .with_exec(["bash", "-euo", "pipefail", "-c", OCAML_TEST_AND_BUILD_SCRIPT])
        )
        await self._sync_step("ocaml build+test", ctr)

    @function
    async def trivy_scan(
        self,
        source: Annotated[
            dagger.Directory,
            DefaultPath("/"),
            Ignore(SOURCE_IGNORES),
        ],
    ) -> str:
        """Run digest-pinned Trivy vuln+secret filesystem scan on the source tree."""
        trivy_cache = dag.cache_volume(TRIVY_CACHE_VOLUME)
        root_entries = await source.entries()

        cmd = ["trivy", "fs", *TRIVY_SCAN_FLAGS]
        if ".trivyignore.yaml" in root_entries:
            cmd.extend(["--ignorefile", "/scan/src/.trivyignore.yaml"])
        elif ".trivyignore" in root_entries:
            cmd.extend(["--ignorefile", "/scan/src/.trivyignore"])
        cmd.append("/scan/src")

        ctr = (
            dag.container(platform=dagger.Platform("linux/amd64"))
            .from_(TRIVY_IMAGE)
            .with_mounted_cache("/root/.cache/trivy", trivy_cache)
            .with_mounted_directory("/scan/src", source)
            .with_exec(cmd)
        )
        await self._sync_step("trivy fs scan", ctr)
        return "trivy fs scan ok"

    @function
    async def ci(
        self,
        source: Annotated[
            dagger.Directory,
            DefaultPath("/"),
            Ignore(SOURCE_IGNORES),
        ],
        git_rev: str = "",
    ) -> str:
        """Run full CI: version parity, digest pins, OCaml build/test/smoke, and Trivy scan."""
        version_summary = await self.check_versions(source)
        await self.check_pins(source)
        await self._build_and_test_ocaml(source)
        await self.trivy_scan(source)
        rev_suffix = f" ({git_rev[:12]})" if git_rev else ""
        return f"ci ok: {version_summary}{rev_suffix}"
