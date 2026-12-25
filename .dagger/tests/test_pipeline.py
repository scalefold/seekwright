"""Stdlib-only unit tests for the seekwright Forgejo/Woodpecker/Dagger CI pipeline."""

from __future__ import annotations

import importlib.util
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKS_PATH = REPO_ROOT / ".dagger" / "src" / "seekwright" / "checks.py"

_SPEC = importlib.util.spec_from_file_location("seekwright_ci_checks", CHECKS_PATH)
assert _SPEC is not None and _SPEC.loader is not None
checks = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(checks)


def _load_parity_texts() -> dict[str, str]:
    return {
        rel: (REPO_ROOT / rel).read_text(encoding="utf-8")
        for rel in checks.VERSION_PARITY_FILES
    }


class TestVersionParity(unittest.TestCase):
    def test_repo_passes_version_parity(self) -> None:
        manifest = json.loads((REPO_ROOT / ".release-please-manifest.json").read_text("utf-8"))
        version = checks.check_version_parity(REPO_ROOT)
        self.assertEqual(version, manifest["."])

    def test_missing_manifest_fails(self) -> None:
        texts = _load_parity_texts()
        del texts[".release-please-manifest.json"]
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn(".release-please-manifest.json", str(ctx.exception))

    def test_invalid_manifest_json_fails(self) -> None:
        texts = _load_parity_texts()
        texts[".release-please-manifest.json"] = "{not-json"
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("invalid JSON", str(ctx.exception))

    def test_dune_project_mismatch_fails(self) -> None:
        texts = _load_parity_texts()
        v = json.loads(texts[".release-please-manifest.json"])["."]
        texts["dune-project"] = texts["dune-project"].replace(f"(version {v})", "(version 9.9.9)")
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("dune-project", str(ctx.exception))

    def test_each_opam_version_mismatch_fails(self) -> None:
        base_texts = _load_parity_texts()
        v = json.loads(base_texts[".release-please-manifest.json"])["."]
        opam_files = (
            "mcp-caps.opam",
            "mcp-caps.opam.template",
            "mcp-caps.opam.locked",
            "seekwright.opam",
            "seekwright.opam.template",
            "seekwright.opam.locked",
        )
        for opam_file in opam_files:
            with self.subTest(opam_file=opam_file):
                texts = dict(base_texts)
                texts[opam_file] = texts[opam_file].replace(f'version: "{v}"', 'version: "9.9.9"', 1)
                with self.assertRaises(ValueError) as ctx:
                    checks.check_version_parity_from_texts(texts)
                self.assertIn(opam_file, str(ctx.exception))

    def test_seekwright_locked_mcp_caps_pin_mismatch_fails(self) -> None:
        texts = _load_parity_texts()
        v = json.loads(texts[".release-please-manifest.json"])["."]
        texts["seekwright.opam.locked"] = texts["seekwright.opam.locked"].replace(
            f'  "mcp-caps" {{= "{v}"}}',
            '  "mcp-caps" {= "9.9.9"}',
            1,
        )
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("seekwright.opam.locked", str(ctx.exception))

    def test_env_example_tag_mismatch_fails(self) -> None:
        texts = _load_parity_texts()
        v = json.loads(texts[".release-please-manifest.json"])["."]
        texts["deploy/compose/.env.example"] = texts["deploy/compose/.env.example"].replace(
            f"SEEKWRIGHT_TAG={v}",
            "SEEKWRIGHT_TAG=9.9.9",
            1,
        )
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("deploy/compose/.env.example", str(ctx.exception))

    def test_compose_yaml_single_occurrence_drift_fails(self) -> None:
        texts = _load_parity_texts()
        v = json.loads(texts[".release-please-manifest.json"])["."]
        texts["deploy/compose/compose.yaml"] = texts["deploy/compose/compose.yaml"].replace(
            f"${{SEEKWRIGHT_TAG:-{v}}}",
            "${SEEKWRIGHT_TAG:-9.9.9}",
            1,
        )
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("deploy/compose/compose.yaml", str(ctx.exception))
        self.assertIn("expected 3 match(es)", str(ctx.exception))

    def test_reference_config_user_agent_mismatch_fails(self) -> None:
        texts = _load_parity_texts()
        v = json.loads(texts[".release-please-manifest.json"])["."]
        texts["docs/reference-config.md"] = texts["docs/reference-config.md"].replace(
            f'user_agent = "seekwright/{v} ',
            'user_agent = "seekwright/9.9.9 ',
            1,
        )
        with self.assertRaises(ValueError) as ctx:
            checks.check_version_parity_from_texts(texts)
        self.assertIn("docs/reference-config.md", str(ctx.exception))


class TestDigestPinsAndDaggerLayout(unittest.TestCase):
    def test_repo_digest_pins_pass(self) -> None:
        errors = checks.check_digest_pins(REPO_ROOT)
        self.assertEqual(errors, [])

    def test_unpinned_woodpecker_image_fails(self) -> None:
        errors = checks.check_digest_pins_from_texts(
            woodpecker_files={".woodpecker/ci.yaml": "steps:\n  - image: alpine/git:v2.49.1\n"},
            dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
        )
        self.assertTrue(any("not @sha256 digest-pinned" in err for err in errors))

    def test_private_image_in_ci_yaml_fails(self) -> None:
        private_img = (
            "registry.hub.selfhosted/fleet/release-pleasejo:v1.1.0"
            "@sha256:f23d416551dc1b371daaf9151260c6bf42aafaa52af8ffa3650f4928372d4fd2"
        )
        errors = checks.check_digest_pins_from_texts(
            woodpecker_files={".woodpecker/ci.yaml": f"steps:\n  - image: {private_img}\n"},
            dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
        )
        self.assertTrue(any("must not use private image" in err for err in errors))

    def test_is_public_image_hygiene(self) -> None:
        public_refs = (
            "alpine/git:v2.49.1@sha256:" + "0" * 64,
            "alpine:3.21@sha256:" + "0" * 64,
            "docker.io/ocaml/opam:debian-13-ocaml-5.3@sha256:" + "0" * 64,
            "registry.dagger.io/engine:v0.21.12@sha256:" + "0" * 64,
            "ghcr.io/org/app:v1.0.0@sha256:" + "0" * 64,
            "quay.io/org/app:v1.0.0@sha256:" + "0" * 64,
            "gcr.io/org/app:v1.0.0@sha256:" + "0" * 64,
            "mcr.microsoft.com/dotnet/runtime:8.0@sha256:" + "0" * 64,
            "DOCKER.IO/OCAML/OPAM:DEBIAN-13-OCAML-5.3@sha256:" + "0" * 64,
        )
        for ref in public_refs:
            with self.subTest(public_ref=ref):
                self.assertTrue(checks.is_public_image(ref))

        private_refs = (
            "",
            "registry.hub.selfhosted/fleet/app:v1@sha256:" + "0" * 64,
            "registry.cluster.local/org/app:v1@sha256:" + "0" * 64,
            "registry.internal/org/app:v1@sha256:" + "0" * 64,
            "registry.lan:5000/org/app:v1@sha256:" + "0" * 64,
            "localhost:5000/org/app:v1@sha256:" + "0" * 64,
            "localhost/org/app:v1@sha256:" + "0" * 64,
            "registry.example.com/org/app:v1@sha256:" + "0" * 64,
            "registry.example.com@sha256:" + "0" * 64,
            "registry.example.com:5000@sha256:" + "0" * 64,
        )
        for ref in private_refs:
            with self.subTest(private_ref=ref):
                self.assertFalse(checks.is_public_image(ref))

    def test_hardcoded_internal_runner_host_in_ci_yaml_fails(self) -> None:
        ci_text = (
            "steps:\n"
            "  - image: registry.dagger.io/engine:v0.21.12"
            "@sha256:b4a1a7b7b663e0da98d7f4c675762d40d78d7e507a5756c4f1015a0e1dd6380a\n"
            "    environment:\n"
            "      _EXPERIMENTAL_DAGGER_RUNNER_HOST: tcp://dagger-engine.ns.svc.cluster.local:1234\n"
        )
        errors = checks.check_digest_pins_from_texts(
            woodpecker_files={".woodpecker/ci.yaml": ci_text},
            dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
        )
        self.assertTrue(any(".svc.cluster.local" in err for err in errors))
        self.assertTrue(any("tcp://" in err for err in errors))

    def test_hardcoded_forgejo_host_in_release_please_yaml_fails(self) -> None:
        rp_img = (
            "registry.hub.selfhosted/fleet/release-pleasejo:v1.1.0"
            "@sha256:f23d416551dc1b371daaf9151260c6bf42aafaa52af8ffa3650f4928372d4fd2"
        )
        for bad_host in ("https://git.internal.example", "'http://git.internal.example'"):
            with self.subTest(bad_host=bad_host):
                rp_text = (
                    "steps:\n"
                    f"  - image: {rp_img}\n"
                    "    environment:\n"
                    f"      FORGEJO_HOST: {bad_host}\n"
                )
                errors = checks.check_digest_pins_from_texts(
                    woodpecker_files={".woodpecker/release-please.yaml": rp_text},
                    dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
                )
                self.assertTrue(any("FORGEJO_HOST" in err for err in errors))

        ok_text = (
            "steps:\n"
            f"  - image: {rp_img}\n"
            "    environment:\n"
            "      FORGEJO_HOST: ${CI_FORGE_URL}\n"
        )
        errors = checks.check_digest_pins_from_texts(
            woodpecker_files={".woodpecker/release-please.yaml": ok_text},
            dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
        )
        self.assertEqual(errors, [])

    def test_external_dagger_dependency_fails(self) -> None:
        bad_dagger_json = json.dumps(
            {
                "name": "seekwright",
                "engineVersion": "v0.21.12",
                "sdk": {"source": "python"},
                "source": ".dagger",
                "dependencies": [{"name": "guard", "source": "https://git.internal.example/org/ci-modules.git/guard"}],
            }
        )
        errors = checks.check_digest_pins_from_texts(
            woodpecker_files={},
            dagger_images={"OCAML_BUILDER_IMAGE": checks.OCAML_BUILDER_IMAGE},
            dagger_json_text=bad_dagger_json,
        )
        self.assertTrue(any("self-contained" in err for err in errors))

    def test_dagger_json_and_sdk_layout(self) -> None:
        cfg = json.loads((REPO_ROOT / "dagger.json").read_text("utf-8"))
        self.assertEqual(cfg["name"], "seekwright")
        self.assertEqual(cfg["engineVersion"], "v0.21.12")
        self.assertEqual(cfg["sdk"], {"source": "python"})
        self.assertEqual(cfg["source"], ".dagger")
        self.assertNotIn("dependencies", cfg)

        init_text = (REPO_ROOT / ".dagger" / "src" / "seekwright" / "__init__.py").read_text("utf-8")
        self.assertIn("from .main import Seekwright as Seekwright", init_text)

        self.assertEqual(
            checks.OCAML_BUILDER_IMAGE,
            "docker.io/ocaml/opam:debian-13-ocaml-5.3"
            "@sha256:cafa9d27c295a906f8352bda7f585dbc78b2f762914fdaa3f8584030c6a8004d",
        )
        self.assertEqual(
            checks.TRIVY_IMAGE,
            "docker.io/aquasec/trivy:0.77.0"
            "@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36",
        )
        self.assertEqual(
            checks.TRIVY_SCAN_FLAGS,
            (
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
            ),
        )


class TestWoodpeckerAndReleaseConfig(unittest.TestCase):
    def test_woodpecker_ci_secret_wiring_and_commands(self) -> None:
        ci_text = (REPO_ROOT / ".woodpecker" / "ci.yaml").read_text("utf-8")

        self.assertIn("- event: pull_request", ci_text)
        self.assertIn("- event: push", ci_text)
        self.assertIn("branch: main", ci_text)
        self.assertEqual(ci_text.count("depends_on: []"), 2)

        # Secret wiring for Dagger runner host and no release/push secrets on PR CI.
        self.assertRegex(
            ci_text,
            r"_EXPERIMENTAL_DAGGER_RUNNER_HOST:\s*\n\s*from_secret:\s*dagger_runner_host",
        )
        self.assertIn('DAGGER_NO_NAG: "1"', ci_text)
        self.assertNotIn("forgejo_release_token", ci_text)
        self.assertNotIn("zot_push", ci_text)
        self.assertNotIn(".svc.cluster.local", ci_text)
        self.assertNotIn("tcp://", ci_text)

        # Expected Dagger entrypoints and release-please fast path.
        self.assertIn("dagger call --progress=plain check-versions", ci_text)
        self.assertIn('dagger call --progress=plain ci --git-rev="${CI_COMMIT_SHA}"', ci_text)

        # Shell variable escaping for Woodpecker envsubst (no single-$ shell vars, no nested $$).
        self.assertIn('files="$${CI_PIPELINE_FILES:-}"', ci_text)
        self.assertIn("$$manifest_ver", ci_text)
        self.assertIn("$$head_ver", ci_text)
        self.assertIsNone(re.search(r"\$\{[^}]*\$\$", ci_text))

    def test_woodpecker_release_please_wiring(self) -> None:
        rp_text = (REPO_ROOT / ".woodpecker" / "release-please.yaml").read_text("utf-8")

        self.assertIn("- event: push", rp_text)
        self.assertIn("branch: main", rp_text)
        self.assertNotIn("pull_request", rp_text)
        self.assertIn("skip_clone: true", rp_text)
        self.assertIn(
            "registry.hub.selfhosted/fleet/release-pleasejo:v1.1.0"
            "@sha256:f23d416551dc1b371daaf9151260c6bf42aafaa52af8ffa3650f4928372d4fd2",
            rp_text,
        )
        self.assertIn("FORGEJO_HOST: ${CI_FORGE_URL}", rp_text)
        self.assertIsNone(re.search(r"FORGEJO_HOST:\s*['\"]?https?://", rp_text, re.IGNORECASE))
        self.assertIn("FORGEJO_OWNER: ${CI_REPO_OWNER}", rp_text)
        self.assertIn("FORGEJO_REPO: ${CI_REPO_NAME}", rp_text)
        self.assertRegex(
            rp_text,
            r"FORGEJO_TOKEN:\s*\n\s*from_secret:\s*forgejo_release_token",
        )
        self.assertIn("- release-pleasejo release", rp_text)
        self.assertIn("- release-pleasejo release-pr", rp_text)

    def test_release_please_config_changelog_host(self) -> None:
        cfg = json.loads((REPO_ROOT / "release-please-config.json").read_text("utf-8"))
        self.assertEqual(cfg.get("changelog-host"), "https://github.com")

    def test_github_workflows_cleanup(self) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        self.assertFalse((wf_dir / "release-please.yml").exists())
        self.assertFalse((wf_dir / "auto-update-pr.yml").exists())

        for kept in ("publish.yml", "pages.yml", "macos.yml", "conformance.yml"):
            self.assertTrue((wf_dir / kept).is_file(), f"missing kept workflow {kept}")

        gh_ci = (wf_dir / "ci.yml").read_text("utf-8")
        self.assertNotIn("push:", gh_ci)
        self.assertNotIn("version-parity:", gh_ci)
        self.assertNotIn("release-please--", gh_ci)
        self.assertIn("pull_request:", gh_ci)
        self.assertIn("workflow_dispatch:", gh_ci)

        gh_image = (wf_dir / "image.yml").read_text("utf-8")
        self.assertNotIn("ocaml-port", gh_image)
        self.assertIn("branches: [main]", gh_image)


class TestErrorFormatting(unittest.TestCase):
    def test_format_exec_error_bounds_output(self) -> None:
        big_stderr = "\n".join(f"err line {i}" for i in range(120))
        formatted = checks.format_exec_error(
            label="ocaml build+test",
            exit_code=2,
            stdout="ok line",
            stderr=big_stderr,
            max_lines=10,
        )
        self.assertIn("ocaml build+test failed (exit 2)", formatted)
        self.assertIn("110 earlier lines omitted", formatted)
        self.assertIn("err line 119", formatted)
        self.assertIn("ok line", formatted)


if __name__ == "__main__":
    unittest.main()
