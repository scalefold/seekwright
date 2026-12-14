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
| `seekwright-macos-arm64.tar.gz` | macOS `arm64` native | `macos-latest` with `brew install gmp`, `ocaml/setup-ocaml`, and `dune build --release @install`, attached to the GitHub Release |
| `SHA256SUMS` | All release tarballs | SHA-256 digests over both tarballs on the GitHub Release |

On macOS, `zarith` (pulled in by `tls`) dynamically links Homebrew's `gmp`.
The intended macOS install channel is a Homebrew tap formula declaring
`depends_on "gmp"` and pointing at the GitHub Release tarball.

Out of scope for v1: Windows builds, `curl | sh` install scripts, static
`libgmp` linking hacks on macOS, and publishing to the public `opam`
repository.

## Cutting a release

Releases are automated by `release-please`
(`.github/workflows/release-please.yml`, `release-please-config.json`,
`.release-please-manifest.json`) via the org-wide `scalefold-release` GitHub
App. `dune-project` remains the package version owner, and every derived
version pin (`*.opam`, `*.opam.template`, `*.opam.locked`,
`deploy/compose/compose.yaml`, `deploy/compose/.env.example`,
`docs/reference-config.md`) is kept in lockstep via `x-release-please` markers
and verified by `test/test_metadata.ml` and `ci.yml`'s `version-parity` job.

1. Merge feature and fix PRs to `main` using Conventional Commit PR titles
   (`fix:` / `feat:` bump patch in `0.x`; `feat!:` / `BREAKING CHANGE:` bump
   minor in `0.x`; `chore:`, `docs:`, `ci:`, `refactor:`, `test:` do not
   trigger a release on their own). Never bump release versions in feature or
   fix PRs — `.github/workflows/ci.yml`'s `version-guard` rejects them.
2. `release-please` opens or updates a rolling `chore(main): release <version>`
   PR carrying the bumped version files and `CHANGELOG.md`. To force a specific
   version (such as a prerelease or `1.0.0`), merge a commit with a
   `Release-As: <version>` footer.
3. Before merging the Release PR, run a quick fresh-eyes onboarding check if
   starter docs changed: from an empty directory with only `README.md` and
   `skills/seekwright/`, verify keyless stdio (`tools/list`), authenticated
   `--http` (`/healthz` + `seekwright.py`), and `deploy/compose` config
   validity so starter docs never silently rot.
4. Merge the Release PR. `scalefold-release` pushes tag `v<version>` at
   `main`'s head and creates the GitHub Release with the generated changelog.
5. Pushing `v<version>` automatically triggers `.github/workflows/publish.yml`,
   which verifies the tag matches `main` and `dune-project`, builds and scans
   the image, pushes to `ghcr.io`, smokes the pushed image and both native
   binaries (`--check` and stdio `tools/list`), attaches the Linux and macOS
   tarballs plus `SHA256SUMS`, and prepends the container image digest to the
   GitHub Release notes.

## Native binary vs. container

- **Local MCP client or CLI**: running the native binary directly is safe and
  avoids container overhead. It is a memory-safe OCaml executable, runs no JS
  or subprocesses, enforces `Policy_net` SSRF vetting in-process, and writes
  nothing to disk by default.
- **Shared or always-on server**: use the container image (`UID 10001`,
  `--read-only` rootfs compatible, `/healthz`) and, when combining paid keys
  with `fetch`, split the search and fetch roles as in
  [`deploying.md`](deploying.md).
