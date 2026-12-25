# Container contract

The published container image (`ghcr.io/scalefold/seekwright:latest` or
`:<version>`) packages a single static `seekwright` binary with CA certificates.
It runs unprivileged as UID/GID `10001`, reads config from
`SEEKWRIGHT_CONFIG`, works with a read-only root filesystem, and defines a
built-in `HEALTHCHECK` on `/healthz`.

## Runtime contract

| Property | Value |
| --- | --- |
| Runtime contents | Minimal base image, `ca-certificates`, and `/usr/local/bin/seekwright` (statically linked, no compiler or package manager at runtime) |
| User and group | `seekwright` (UID `10001`, GID `10001`) |
| Working directory | `/var/lib/seekwright` (`0755`, owned `10001:10001`), the mount point for optional disk writers |
| Default config path | `SEEKWRIGHT_CONFIG=/etc/seekwright/config.toml` (`/etc/seekwright` is not baked into the image) |
| `ENTRYPOINT` | `["seekwright"]` (arguments pass directly to the server) |
| `HEALTHCHECK` | `wget -q -O /dev/null http://127.0.0.1:8000/healthz` |
| Root filesystem | Read-only compatible (`--read-only --tmpfs /tmp`) when no disk writers are enabled |

No config file is baked into the image. Bind-mount your TOML config at
`/etc/seekwright/config.toml` and pass provider keys through environment
variables. A container that receives keys from a secret manager needs no
mounted volumes at all.

## Running the container

```bash
# Loopback HTTP on the host with keyless defaults (no config file, no provider keys)
docker run --rm -p 127.0.0.1:8000:8000 \
  ghcr.io/scalefold/seekwright:latest --http --host 0.0.0.0

# Keyed provider, persistent usage journal, and a pinned bearer token
docker run --rm -p 127.0.0.1:8000:8000 \
  -e SEEKWRIGHT_EXA_API_KEY \
  -e SEEKWRIGHT_API_KEY \
  -v "$PWD/config:/etc/seekwright:ro" \
  -v seekwright-journal:/var/lib/seekwright \
  ghcr.io/scalefold/seekwright:latest --http --host 0.0.0.0
```

`--host 0.0.0.0` is required to reach the published port from the host. The
default bind address is loopback inside the container's own network namespace:
without `--host 0.0.0.0`, the container's internal `HEALTHCHECK` turns healthy
while every request forwarded through `-p` fails.

HTTP mode enforces bearer-token authentication by default. Set
`SEEKWRIGHT_API_KEY` to pin a token across restarts; leave it unset to generate
an ephemeral token printed once to stderr. Pass `--no-auth` only behind a
trusted proxy or service mesh (this logs `http.auth_disabled`).

Pass `--allowed-host` for any hostname and port clients or proxies send in the
`Host` header. A `421 Invalid Host header` response means the requested host is
missing from that allowlist. The allowlist is checked on every request,
including keep-alive `/mcp` connections. `GET /healthz` is exempt from both the
`Host` allowlist and bearer-token authentication so Kubernetes probes using the
pod IP work without a token, and it stays secret-free.

With no config file, the container starts on the three keyless providers and
logs its startup summary to stderr:

```
INFO startup providers="exa:free,parallel:free,freeserp" unsupported=null \
  default_provider=null providers_defaulted=true fetch=true \
  fetch_extractor="stdlib" fetch_primary="http" agent=null
```

`GET /healthz` then returns:

```json
{"status":"ok","providers":["exa:free","parallel:free","freeserp"],"default_provider":null,"uptime_s":4}
```

A REST call naming an unconfigured or unknown provider returns HTTP 400 listing
the enabled providers:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/search \
  -H "Authorization: Bearer ${SEEKWRIGHT_API_KEY}" \
  -H 'content-type: application/json' \
  -d '{"query":"anything","provider":"no-such-provider"}'
# {"error":"Provider 'no-such-provider' is not enabled on this server.
#  Available: exa:free, parallel:free, freeserp. Retry with one of those."}
```

Pass either your configured `SEEKWRIGHT_API_KEY` or the ephemeral bearer token
printed to stderr at startup. Omitting the `Authorization` header returns
`401 Unauthorized` unless `--no-auth` is set.

Stdio mode works without `--http`:

```bash
docker run -i --rm ghcr.io/scalefold/seekwright:latest
```

The container speaks MCP over stdin/stdout using keyless defaults and exits
cleanly on EOF. Logs always go to stderr so stdout stays reserved for JSON-RPC.

In HTTP mode, `SIGTERM` triggers a graceful drain: `docker stop` logs
`INFO http.stopping grace_seconds=10.0` and exits **0**, allowing in-flight
requests to finish before shutdown.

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

Rehearse your config and mounts with `--check`:

```bash
docker run --rm \
  -v "$PWD/config:/etc/seekwright:ro" \
  -v seekwright-state:/var/lib/seekwright \
  ghcr.io/scalefold/seekwright:latest --check
```

`--check` reads the mounted file through `SEEKWRIGHT_CONFIG`, prints the
enabled and built providers and cache status, and sends no billable requests.
The process creates the cache directory (`0700`) and opens the usage journal at
startup so an unwritable bind mount fails immediately at boot instead of on the
first request. With `history_path` set on a read-only or unwritable mount:

```
seekwright: not writable: /var/lib/seekwright/usage.jsonl (io)     # exit 1
```

An unwritable `cache_dir` causes `--check` to report
`cache ... UNAVAILABLE: the writable root ... could not be created as a directory`
and exit 1. Any mounted state directory must be writable by UID/GID
`10001:10001`; Docker named volumes inherit that ownership from
`/var/lib/seekwright` in the image.

Without disk-writing keys enabled, `seekwright` writes nothing to disk and runs
cleanly with a read-only root filesystem:

```bash
docker run --rm --read-only --tmpfs /tmp -p 127.0.0.1:8000:8000 \
  ghcr.io/scalefold/seekwright:latest --http --host 0.0.0.0
```

Add a writable mount only for paths you explicitly configure.

## Upgrades and rollback

Each published image carries OCI labels `org.opencontainers.image.version` (the
release version) and `org.opencontainers.image.revision` (the Git commit built
into the image).

Rolling back means running the previous image tag. There are no schema
migrations or state upgrades: the usage journal is append-only JSONL and the
page cache is disposable, so an older version reads both cleanly.

Before switching tags, run `--check` against your config with the candidate
image. It exits non-zero on any setting the binary cannot honor, including a
missing API key for an enabled provider, an unwritable cache root, or a failed
provider probe. A deployment enabling only keyless MCP providers (`exa:free`
and `parallel:free`) still exits **0** because those providers have no HTTP
readiness probe. See
[`configuration.md`](configuration.md#flags-combination-guards-exit-codes) for
the full exit-code contract.
