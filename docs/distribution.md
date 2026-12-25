# Distribution

How `seekwright` is built and shipped. Container internals live in
[`container.md`](container.md); the two-role Compose setup lives in
[`deploying.md`](deploying.md).

## Artifacts and channels

A `v*` tag push runs `.github/workflows/publish.yml` and publishes:

| Artifact | Target | How it is built |
| --- | --- | --- |
| `ghcr.io/scalefold/seekwright:<version>` (and `:latest`) | Linux `x86_64` container | `Containerfile` on `alpine:3.22` (`dune build --profile=static @install`), Trivy-scanned (`CRITICAL,HIGH`, `ignore-unfixed=false`) |
| `seekwright-linux-x86_64.tar.gz` | Linux `x86_64` native | Static musl binary extracted from the built container image and attached to the GitHub Release |
| `seekwright-macos-arm64.tar.gz` | macOS `arm64` native | `macos-latest` via `.github/workflows/macos.yml` (`brew install gmp`, `ocaml/setup-ocaml`, `dune build --release @install`, `strip`, and ad-hoc `codesign --force --sign -`), attached to the GitHub Release |
| `SHA256SUMS` | All release tarballs | SHA-256 digests over both tarballs on the GitHub Release |

On macOS, `zarith` (pulled in by `tls`) dynamically links Homebrew's `gmp`.
On Apple Silicon (`arm64`), `strip` invalidates the linker's ad-hoc Mach-O code
signature and causes `SIGKILL` on launch unless the binary is re-signed, so the
macOS build re-signs with `codesign --force --sign -` and verifies with
`codesign --verify --strict` before running its smoke checks.
The intended macOS install channel is a Homebrew tap formula declaring
`depends_on "gmp"` and pointing at the GitHub Release tarball.

Out of scope for v1: Windows builds, `curl | sh` install scripts, static
`libgmp` linking hacks on macOS, and publishing to the public `opam`
repository.

## Cutting a release

Releases are automated by `release-please`
(`.woodpecker/release-please.yaml`, `release-please-config.json`,
`.release-please-manifest.json`), with primary CI running on Woodpecker and
Dagger (`.woodpecker/ci.yaml`, `.dagger/`) and GitHub receiving mirrored `main`
commits and `v*` tags for public release artifacts. `dune-project` owns the
package version, and every derived version pin (`*.opam`, `*.opam.template`,
`*.opam.locked`, `deploy/compose/compose.yaml`, `deploy/compose/.env.example`,
`docs/reference-config.md`) is kept in lockstep via `x-release-please` markers
and verified by `test/test_metadata.ml` and `dagger call check-versions`
(`.dagger/src/seekwright/checks.py`).

1. Merge feature and fix PRs to `main` using Conventional Commit PR titles
   (`fix:` / `feat:` bump patch in `0.x`; `feat!:` / `BREAKING CHANGE:` bump
   minor in `0.x`; `chore:`, `docs:`, `ci:`, `refactor:`, `test:` do not
   trigger a release on their own). Never bump release versions in feature or
   fix PRs: `version-guard` in `.woodpecker/ci.yaml` and
   `.github/workflows/ci.yml` rejects them.
2. `release-please` opens or updates a rolling `chore(main): release <version>`
   PR carrying the bumped version files and `CHANGELOG.md`. To force a specific
   version (such as a prerelease or `1.0.0`), merge a commit with a
   `Release-As: <version>` footer.
3. Before merging the Release PR, if starter docs changed, verify them from an
   empty directory containing only `README.md` and `skills/seekwright/`: check
   keyless stdio (`tools/list`), authenticated `--http` (`/healthz` +
   `seekwright.py`), and `deploy/compose` config validity. Optionally run
   `.github/workflows/macos.yml` on `macos-latest` before cutting the tag.
4. Merge the Release PR. Because `release-please-config.json` sets
   `"draft": true` and `"force-tag-creation": true`, `release-please`
   creates a **draft** release with the generated changelog and pushes tag
   `v<version>` at `main`'s head. When `main` and `v<version>` mirror to
   GitHub, no public GitHub Release is published until all artifacts pass.
5. Pushing `v<version>` automatically triggers `.github/workflows/publish.yml`:
   - `prepare` verifies the tag matches `main` and `dune-project`.
   - `build-linux` (container build, Trivy scan, static binary extraction and
     smoke) and `build-macos` (via reusable `.github/workflows/macos.yml`) run
     in parallel with read-only permissions and upload short-lived workflow
     artifacts without pushing to GHCR or editing the release.
   - `release` runs only after both builds pass: it loads and pushes the
     scanned container image to `ghcr.io`, smokes the pulled image, computes
     `SHA256SUMS` over both tarballs, and creates the GitHub Release (or
     updates an existing draft with `--draft=false`) atomically with all three
     assets and the container image digest in the release notes.
6. Before announcing the release, run the clean-environment checklist in
   [`dev/release-qa.md`](dev/release-qa.md).

## On-demand macOS CI and release backfill

- **Cost-controlled macOS CI (`.github/workflows/macos.yml`)**: normal code,
  docs, site, and rolling `release-please--*` PRs burn zero macOS runner
  minutes. The `macos-latest` build runs automatically only on `workflow_call`
  (from `publish.yml`), `workflow_dispatch`, PRs touching macOS build plumbing
  (`.github/workflows/publish.yml`, `.github/workflows/macos.yml`,
  `dune-project`, `*.opam`, `*.opam.template`), or any PR carrying the opt-in
  `test-macos` label (including a `release-please--*` PR right before merge).
- **Backfilling an existing release (`workflow_dispatch` on `publish.yml`)**:
  to attach or refresh assets on an already-tagged release (for example,
  backfilling `seekwright-macos-arm64.tar.gz` onto an older tag after fixing
  macOS CI on `main`), dispatch `.github/workflows/publish.yml` with the
  existing `tag` (e.g. `v0.2.2`) and `mode`:
  - `macos-only` (default): skips the `tag == main` guard and `build-linux`,
    builds `seekwright-macos-arm64.tar.gz` at that tag's commit, updates
    `SHA256SUMS` while preserving the Linux digest, uploads both with
    `--clobber`, and publishes the release only if it was a draft that already
    has `seekwright-linux-x86_64.tar.gz` attached.
  - `all`: runs the full Linux + macOS + GHCR publish flow for the specified
    existing tag without requiring it to match `main`'s head.

## Native binary vs. container

- **Local MCP client or CLI**: running the native binary directly is safe and
  avoids container overhead. It is a memory-safe OCaml executable, runs no JS
  or subprocesses, enforces `Policy_net` SSRF vetting in-process, and writes
  nothing to disk by default.
- **Shared or always-on server**: use the container image (`UID 10001`,
  `--read-only` rootfs compatible, `/healthz`) and, when combining paid keys
  with `fetch`, split the search and fetch roles as in
  [`deploying.md`](deploying.md).
