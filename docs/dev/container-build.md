# Container build internals

Maintainer reference for building, scanning, and verifying the `seekwright` OCI
image from source. For running the published image, mounts, environment
variables, and upgrades or rollback, see [`../container.md`](../container.md).

## Building from source

```bash
VERSION="$(sed -n 's/^(version \(.*\))/\1/p' dune-project)"
DOCKER_BUILDKIT=1 docker build \
  -f Containerfile \
  --build-arg SEEKWRIGHT_VERSION="$VERSION" \
  --build-arg SEEKWRIGHT_REVISION="$(git rev-parse HEAD)" \
  -t seekwright-ocaml:dev .
```

BuildKit selects **`Containerfile.dockerignore`** automatically, because it
looks for `<dockerfile>.dockerignore` before `.dockerignore`. That matters here
more than usual: the context this build needs is `lib/`, `bin/`, the two `.opam`
manifests with their locks, and the dune files; everything else stays out of it.
The suites (`test/`, `live/`), the repo instruments (`tools/`), and every prose
tree are excluded, so nothing test-only can reach a published image. The build
context is ~18 kB, containing only `lib/`, `bin/`, the dune files, and the two
`.opam` manifests with their locks.

podman needs the flag spelled out: its default ignore file is `.containerignore`,
which this repository does not carry, so nothing else would keep the test trees
out of the context:

```bash
podman build --format docker -f Containerfile \
  --ignorefile Containerfile.dockerignore \
  --build-arg SEEKWRIGHT_VERSION="$VERSION" -t seekwright-ocaml:dev .
```

`--format docker` is not cosmetic: podman's default OCI format ignores the
`HEALTHCHECK` instruction, so the image would carry no probe.

## What the build does, and why each part is there

**Base: `alpine:3.22` (both stages).** The scan gate fails on `CRITICAL` and
`HIGH` findings with `--ignore-unfixed=false`; Debian `trixie-slim` carried
unfixed `HIGH` CVEs (`util-linux`, `zlib`, `perl`), whereas `alpine:3.22`
scanned clean at that severity. Both stages use Alpine because the executable is
musl-linked, so a glibc builder would produce a binary this runtime cannot
`exec`.

**Dependencies come from the committed lock files.** `seekwright.opam.locked`
and `mcp-caps.opam.locked` are installed with
`opam install --deps-only --locked`, against the opam-repository snapshot they
were resolved against (`SEEKWRIGHT_OPAM_REPOSITORY`, pinned to a commit in the
URL). One row is rewritten, and the rewrite is guarded:

- The lock files were exported from a host switch using the distribution
  compiler, so they pin `ocaml-system 5.3.0`. A container builds its own musl
  compiler, which opam names `ocaml-base-compiler`.
- The build therefore rewrites that one row, refuses if the row is not there to
  rewrite, and then rewrites it *back* and `cmp`s against the committed file. If
  a future lock drifts, or the `sed` stops matching, the build fails instead of
  quietly resolving 100 packages freely.
- `--no-depexts` skips opam's system-package name matching: the `apk` line
  installs the C libraries the `conf-*` packages probe, and those packages then
  check for themselves, which is the stronger test.

**The `apk` line is the toolchain the manifests need:** `gmp-dev` and
`gmp-static` (zarith, linked statically via `dune build --profile=static`),
`pkgconfig`, `liburing-dev`, and `linux-headers`. `uring`'s vendored liburing
headers include `linux/swab.h`, which musl does not ship, so that one missing
package fails the dependency build. None of it reaches the runtime layer.

**Version labels are checked, not trusted.** `dune-project`'s `(version …)` is
the one version owner: `lib/version.ml` is generated from it, and
`dune build version.txt` renders it for a step that cannot read a dune file.
`SEEKWRIGHT_VERSION` must equal that line; the runtime stage compares them and
fails if the `--build-arg` disagrees with the tree it is reading. Never spell
the number anywhere else; a bump lands on `dune-project` plus the regenerated
`.opam` files, which are committed and never hand-edited. `Version.mcp_server`
(`0.1.0`) is deliberately never the label: that is the MCP `serverInfo`
identity, not the release.

## Runtime layer and server internals

- **Static linking and runtime packages:** `dune build --profile=static`
  produces a stripped static musl ELF linked against `libgmp.a`, so `readelf -d`
  reports no `NEEDED` shared libraries and neither `gmp` nor `liburing` is
  needed at runtime. The runtime layer carries only `ca-certificates` (the trust
  store `ca-certs` reads) and `/usr/local/bin/seekwright` (no `seekwright-live`,
  no sources, no tests, no compiler, no opam, no dune).
- **Explicit group and writable mount point:** busybox `adduser -S` alone puts a
  system user in `nogroup`, so `Containerfile` creates the `seekwright` group
  and user explicitly with UID and GID `10001` and creates `/var/lib/seekwright`
  (`0755`, `10001:10001`) with `install -d`.
- **Fail-fast journal mount check (`Usage.create`):** `Usage.create` opens the
  `[dashboard] history_path` journal file at startup precisely so an unwritable
  bind mount fails at boot
  (`seekwright: not writable: /var/lib/seekwright/usage.jsonl (io)`, exit 1)
  rather than on the first append. The cache directory (`[fetch] cache_dir`) is
  created with mode `0700` by the process; `--check` validates both and reports
  `cache … UNAVAILABLE: the writable root … could not be created as a directory`
  with exit 1 when unwritable (see
  [`../configuration.md#flags-combination-guards-exit-codes`](../configuration.md#flags-combination-guards-exit-codes)).
- **`mcp-kit` `Origin` and `Host` handling:** because `mcp-kit`'s Cohttp-Eio
  adapter owns `Origin` but not `Host`, `lib/server.ml` re-applies the
  `--allowed-host` allowlist per request on a keep-alive `/mcp` connection
  (returning `421 Invalid Host header` on mismatch). `/healthz` is kept outside
  both the `Host` allowlist and the bearer-token check so a kubelet probe with
  the pod IP in `Host` and no token succeeds, and `/healthz` stays secret-free
  for that reason.

## Trivy scan policy

The CI scan gate (`.github/workflows/image.yml`) enforces:

```bash
trivy image --severity CRITICAL,HIGH --ignore-unfixed=false seekwright-ocaml:dev
```

Because `--ignore-unfixed` stays off, any unfixed `CRITICAL` or `HIGH` finding
fails the build rather than being suppressed; the fix is a base-pin bump (or
dependency refresh) in the same change.

Two limits of that scan apply:

- It covers the **Alpine runtime layer** (the Alpine base, `musl`, `apk-tools`,
  OpenSSL's `libcrypto3`/`libssl3`, `zlib`, `ca-certificates`, and the busybox
  utilities), which is where OS-level CVEs live.
- It does **not** cover the OCaml dependency graph. Trivy has no parser for opam
  or `*.opam.locked` files. Reproducibility for the OCaml dependency set relies
  instead on the committed lock files and the pinned
  `SEEKWRIGHT_OPAM_REPOSITORY` snapshot, so dependency upgrades land as a lock
  refresh in a single commit.

When the base image or repository picks up a finding, bump `FROM alpine:3.22`
(or a newer branch once it scans clean), re-verify `ldd`, and re-scan in the
same pull request. The image job passes a per-run `SEEKWRIGHT_APK_REFRESH`
build arg so BuildKit's cache cannot reuse an `apk upgrade` layer older than a
repository patch.

## What `.github/workflows/image.yml` asserts

`.github/workflows/image.yml` builds the image, scans it, and then runs the
container as shipped. A green `dune runtest` says nothing about a static musl
binary inside the minimal Alpine layer, so each step is a contract about the
running image:

| Assertion | Why it is there |
| --- | --- |
| `id -u` and `id -g` are 10001 | `USER` and the explicit group took effect |
| `--help` prints `seekwright: unknown flag --help` and exits 2 | the usage stance survives packaging; there is no help screen to drift |
| stdio `initialize` then `tools/list` names `search`, `fetch` and `answer` | the three tools are registered in the shipped binary, with the 18-name provider enum in their schemas |
| `GET /healthz` answers 200 with `status`, `providers` and `uptime_s` | the HTTP path and its health route work in the runtime layer |
| `POST /api/v1/search` with an unknown provider answers 400 naming it | the REST projection is wired and its refusal lists this build's names |
| `docker stop` exits 0 after `INFO http.stopping` | SIGTERM drains rather than cutting |
| `--read-only --tmpfs /tmp` serves `/healthz` | the no-writes default holds in a hardened container |
| a mounted `/etc/seekwright` config plus a `/var/lib/seekwright` volume passes `--check`, then the journal file and cache directory exist | verifies mounted config and volume initialization end-to-end |
| `ldd` reports no shared library dependencies, and no `ocaml`/`opam`/`dune`/`gcc`/`as`, no `/src`, `/opam`, `/app` | the runtime layer is the static binary plus the trust store |

CI runs this sequence on every image build. For runtime contract details,
mounts, and upgrade/rollback semantics, see [`../container.md`](../container.md)
and
[`../configuration.md#flags-combination-guards-exit-codes`](../configuration.md#flags-combination-guards-exit-codes).
