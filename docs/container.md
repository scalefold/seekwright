# Container contract

One `Containerfile`, one image, one binary. The container runs as UID/GID `10001`,
reads `SEEKWRIGHT_CONFIG`, and defines a busybox `HEALTHCHECK` on `/healthz`.

## Building it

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
The suites (`test/`, `live/`), the repo instruments (`tools/`) and every
prose tree are excluded, so nothing test-only can reach a published image.
The build context is ~18 kB, containing only `lib/`, `bin/`, the dune files, and
the two `.opam` manifests with their locks.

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
unfixed `HIGH` CVEs (`util-linux`, `zlib`, `perl`), whereas `alpine:3.22` scanned
clean at that severity. Both stages use Alpine because the executable is
musl-linked, so a glibc builder would produce a binary this runtime cannot
`exec`.

**Dependencies come from the committed lock files.** `seekwright.opam.locked` and
`mcp-caps.opam.locked` are installed with `opam install --deps-only --locked`,
against the opam-repository snapshot they were resolved against
(`SEEKWRIGHT_OPAM_REPOSITORY`, pinned to a commit in the URL). One row is
rewritten, and the rewrite is guarded:

- The lock files were exported from a host switch using the distribution
  compiler, so they pin `ocaml-system 5.3.0`. A container builds its own musl
  compiler, which opam names `ocaml-base-compiler`.
- The build therefore rewrites that one row, refuses if the row is not there to
  rewrite, and then rewrites it *back* and `cmp`s against the committed file. If a
  future lock drifts, or the `sed` stops matching, the build fails instead of
  quietly resolving 100 packages freely.
- `--no-depexts` skips opam's system-package name matching: the `apk` line installs
  the C libraries the `conf-*` packages probe, and those packages then check for
  themselves, which is the stronger test.

**The apk line is the toolchain the manifests need**: `gmp-dev` and `gmp-static`
(zarith, linked statically via `dune build --profile=static`), `pkgconfig`,
`liburing-dev` and `linux-headers` — `uring`'s vendored liburing headers include
`linux/swab.h`, which musl does not ship, so that one missing package fails the
dependency build. None of it reaches the runtime layer.

**Version labels are checked, not trusted.** `dune-project`'s `(version …)` is
the one version owner: `lib/version.ml` is generated from it, and
`dune build version.txt` renders it for a step that cannot read a dune file.
`SEEKWRIGHT_VERSION` must equal that line; the runtime stage compares them and
fails if the `--build-arg` disagrees with the tree it is reading. Never spell
the number anywhere else; a bump lands on `dune-project` plus the regenerated
`.opam` files, which are committed and never hand-edited.
`Version.mcp_server` (`0.1.0`) is deliberately never the label: that is the MCP
`serverInfo` identity, not the release.

## What the image contains

| Layer content | Value |
| --- | --- |
| Runtime packages | `ca-certificates` (the trust store `ca-certs` reads) and nothing else: the binary is statically linked against musl and `libgmp.a`, so neither `gmp` nor `liburing` is needed at runtime |
| Binaries | `/usr/local/bin/seekwright` only. No `seekwright-live`, no sources, no tests, no compiler, no opam, no dune |
| Binary linking | Stripped static musl ELF (`dune build --profile=static`); `readelf -d` reports no `NEEDED` shared libraries |
| Image size | Minimal Alpine base + `ca-certificates` + stripped static musl binary (inspect with `docker image inspect -f '{{.Size}}' <image>`) |
| User | `seekwright`, uid and gid **10001**, group made explicitly: busybox `adduser -S` alone puts a system user in `nogroup` |
| Working directory | `/var/lib/seekwright`, `0755`, owned `10001:10001` — the mount point for opt-in writers |
| Environment | `SEEKWRIGHT_CONFIG=/etc/seekwright/config.toml`; `/etc/seekwright` itself is **not** in the image |
| `ENTRYPOINT` | `["seekwright"]` — arguments go straight to the server |
| `HEALTHCHECK` | busybox `wget -q -O /dev/null http://127.0.0.1:8000/healthz` |

The config file is not baked in: it names providers and never holds a key, so
bind-mount it. Keys come from the environment only, so a container that gets keys
from a secret store needs no volume at all.

## Running it

```bash
# loopback HTTP on the host, keyless providers only — no secrets, no keys
docker run --rm -p 127.0.0.1:8000:8000 seekwright-ocaml:dev --http --host 0.0.0.0

# a keyed provider, a journal, and one shared bearer token
docker run --rm -p 127.0.0.1:8000:8000 \
  -e SEEKWRIGHT_EXA_API_KEY \
  -e SEEKWRIGHT_API_KEY \
  -v "$PWD/config:/etc/seekwright:ro" \
  -v seekwright-journal:/var/lib/seekwright \
  seekwright-ocaml:dev --http --host 0.0.0.0
```

**`--host 0.0.0.0` is what makes the published port reachable.** The default bind
is loopback, and inside a container that is the container's own loopback: without
the flag the server starts, the image's `HEALTHCHECK` goes `healthy` (the probe
runs in the container's network namespace, where it is reachable), and every
request from the host through `-p` is refused. `--http` enforces bearer-token
authentication by default: set `SEEKWRIGHT_API_KEY` to pin the token across
restarts, otherwise an ephemeral key is generated and printed once to stderr. Pass
`--no-auth` only behind a trusted proxy or mesh (which logs `http.auth_disabled`).
`--allowed-host` adds names to the Host allowlist when you publish the port under
another name; a `421 Invalid Host header` means a name is missing there, not that
the check should go away. Because `mcp-kit`'s adapter owns `Origin` but not
`Host`, the allowlist is re-applied per request on a keep-alive `/mcp`
connection. `/healthz` is deliberately outside that allowlist and
the bearer-token check so a kubelet probe with the pod IP in `Host` and no token
works, and it stays secret-free for that reason.

With no config file the image starts on the keyless three and says so on stderr:

```
INFO startup providers="exa:free,parallel:free,freeserp" unsupported=null \
  default_provider=null providers_defaulted=true fetch=true \
  fetch_extractor="stdlib" fetch_primary="http" agent=null
```

`GET /healthz` then answers `{"status":"ok","providers":["exa:free","parallel:free",
"freeserp"],"default_provider":null,"uptime_s":4}`, and a REST call that names a
provider this build did not compile is a 400 that lists what it did:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/search \
  -H "Authorization: Bearer ${SEEKWRIGHT_API_KEY}" \
  -H 'content-type: application/json' \
  -d '{"query":"anything","provider":"no-such-provider"}'
# {"error":"Provider 'no-such-provider' is not enabled on this server.
#  Available: exa:free, parallel:free, freeserp. Retry with one of those."}
```

(Pass the `SEEKWRIGHT_API_KEY` you configured, or the ephemeral bearer token printed to stderr on startup; omitting the `Authorization` header returns `401 Unauthorized` unless `--no-auth` is set.)

Stdio works the same way: `docker run -i --rm seekwright-ocaml:dev` speaks MCP on
stdin/stdout with the keyless defaults, and EOF closes it. Logs go to stderr
only; stdout stays the JSON-RPC channel.

`SIGTERM` drains: `docker stop` on a running server logs `INFO http.stopping
grace_seconds=10.0` and the container exits **0**, so a rollout waits for in-flight
calls rather than cutting them.

### Mounts, and what happens when one is not writable

Two runtime config keys opt into writing under `/var/lib/seekwright` (plus
`[fetch] capture_dir` if enabled for extractor evaluation):

```toml
default_provider = "exa:free"

[providers]
[providers."exa:free"]
enabled = true

[dashboard]
history_path = "/var/lib/seekwright/usage.jsonl"

[fetch]
cache_dir = "/var/lib/seekwright/cache"
```

```bash
docker run --rm -v "$PWD/config:/etc/seekwright:ro" \
  -v seekwright-state:/var/lib/seekwright seekwright-ocaml:dev --check
```

`--check` reads the mounted file through `SEEKWRIGHT_CONFIG`, reports the names it
built and the cache it opened, and dials nothing that bills. It is the rehearsal
for the mount: the cache directory is created (`0700`) by the process, and the
journal file is opened at startup — `Usage.create` opens it precisely so an
unwritable bind mount fails at boot rather than on the first append. So with
`history_path` set and no writable mount:

```
seekwright: not writable: /var/lib/seekwright/usage.jsonl (io)     # exit 1
```

and `--check` says the same about the cache in its report
(`cache … UNAVAILABLE: the writable root … could not be created as a directory`)
and also exits 1. A mounted directory has to be writable by **10001:10001**; a
named volume gets that from the image's own `install -d`.

Without either key the process writes nothing, so the root filesystem can be
read-only:

```bash
docker run --rm --read-only --tmpfs /tmp -p 127.0.0.1:8000:8000 \
  seekwright-ocaml:dev --http --host 0.0.0.0
```

Add a writable mount only where you configured a path to write.

## Scanning it

The CI scan gate (`.github/workflows/image.yml`) enforces:

```bash
trivy image --severity CRITICAL,HIGH --ignore-unfixed=false seekwright-ocaml:dev
```

Because `--ignore-unfixed` stays off, any unfixed `CRITICAL` or `HIGH` finding
fails the build rather than being suppressed; the fix is a base-pin bump (or
dependency refresh) in the same change.

Two limits of that scan are worth noting:

- It covers the **Alpine runtime layer** — the Alpine base, `musl`, `apk-tools`,
  OpenSSL's `libcrypto3`/`libssl3`, `zlib`, `ca-certificates`, and the busybox
  utilities — which is where OS-level CVEs live.
- It does **not** cover the OCaml dependency graph. Trivy has no parser for opam
  or `*.opam.locked` files. Reproducibility for the OCaml dependency set relies
  instead on the committed lock files and the pinned `SEEKWRIGHT_OPAM_REPOSITORY`
  snapshot, so dependency upgrades land as a lock refresh in a single commit.

When the base image or repository picks up a finding, bump `FROM alpine:3.22`
(or a newer branch once it scans clean), re-verify `ldd`, and re-scan in the
same pull request. The image job passes a per-run `SEEKWRIGHT_APK_REFRESH`
build arg so BuildKit's cache cannot reuse an `apk upgrade` layer older than a
repository patch.

## What the image job asserts

`.github/workflows/image.yml` builds the image, scans it, and then runs the
container as shipped — the point being that a green `dune runtest` says nothing
about a static musl binary inside the minimal Alpine layer. Each step is a
contract about the running image:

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

CI runs this sequence on every image build.

## Upgrades and rollback

The image carries OCI labels `org.opencontainers.image.version` (guaranteed to
equal `dune-project`'s version) and `org.opencontainers.image.revision` (the
commit passed at build time). Rollback is "run the previous tag": nothing migrates,
there is no state to roll forward — the journal is append-only JSONL and the
cache is disposable, so an older binary can read both. A `--check` against the
candidate config before the swap is the whole rehearsal: it exits non-zero on
anything this build cannot honour, including a provider whose key is missing and
a cache root it cannot create. A deployment whose only enabled names are
MCP-only free providers still exits **0**: those names are carried but have no
connectivity probe, and an unprobed name is not a failed check. Exit 1 means the
config names something this binary cannot honour or a probe failed — see
[`configuration.md`](configuration.md#flags-combination-guards-exit-codes).
