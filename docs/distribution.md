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

`dune-project` is the single version owner; never spell the release number
anywhere else.

1. Update `(version …)` in `dune-project`, regenerate the `.opam` files
   (`dune build @install`), and merge to `main`.
2. Run a quick fresh-eyes onboarding check: from an empty directory with only
   `README.md` and `skills/seekwright/`, verify keyless stdio (`tools/list`),
   authenticated `--http` (`/healthz` + `seekwright.py`), and `deploy/compose`
   config validity so starter docs never silently rot.
3. Push tag `v<version>` pointing at `main`'s head.
4. `.github/workflows/publish.yml` refuses any tag that does not match `main`
   and `dune-project`, builds and scans the image, pushes to `ghcr.io`, smokes
   the pushed image and both native binaries (`--check` and stdio `tools/list`),
   and creates the GitHub Release (marking `*-*` tags as prereleases).

## Native binary vs. container

- **Local MCP client or CLI**: running the native binary directly is safe and
  avoids container overhead. It is a memory-safe OCaml executable, runs no JS
  or subprocesses, enforces `Policy_net` SSRF vetting in-process, and writes
  nothing to disk by default.
- **Shared or always-on server**: use the container image (`UID 10001`,
  `--read-only` rootfs compatible, `/healthz`) and, when combining paid keys
  with `fetch`, split the search and fetch roles as in
  [`deploying.md`](deploying.md).
