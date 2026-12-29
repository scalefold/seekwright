# Deploying seekwright

Pick the smallest deployment shape that fits how you run it:

| Shape | When to use it |
| --- | --- |
| **Local stdio** | One user on a laptop or devbox with an MCP client. No open port, no bearer token. |
| **Single-container HTTP** | Shared or remote MCP or REST listener, or running behind a proxy or gateway (such as LiteLLM, Caddy, Traefik, or Kubernetes). |
| **Two-role Compose (`deploy/compose/`)** | Mixing paid provider API keys with `fetch` on a shared host when you want credential and network isolation between them. |

---

## 1. Local stdio (recommended for personal use)

`seekwright` defaults to stdio MCP when `--http` is omitted. Running the native
binary directly is safe for personal use: it enforces in-process SSRF
protection, spawns no subprocesses, and writes nothing to disk by default. If
you want OS-level container isolation on top, run stdio inside Docker:

```bash
docker run -i --rm \
  --read-only \
  --tmpfs /tmp \
  --cap-drop=ALL \
  --security-opt=no-new-privileges:true \
  -v ~/.config/seekwright/config.toml:/etc/seekwright/config.toml:ro \
  -e SEEKWRIGHT_EXA_API_KEY \
  ghcr.io/scalefold/seekwright:latest
```

Omit `-v` and `-e` to run keyless on `exa:free`, `parallel:free`, and `freeserp`.

---

## 2. Single-container HTTP (standalone or behind a proxy/gateway)

```bash
docker run -d --name seekwright \
  --restart unless-stopped \
  --read-only \
  --tmpfs /tmp \
  --cap-drop=ALL \
  --security-opt=no-new-privileges:true \
  -p 127.0.0.1:8000:8000 \
  -e SEEKWRIGHT_API_KEY="replace-with-strong-token" \
  ghcr.io/scalefold/seekwright:latest \
  --http --host 0.0.0.0
```

Key flags when running behind a reverse proxy, gateway (such as LiteLLM), or
orchestrator (such as Kubernetes):

- **Bind address:** `--host 0.0.0.0` is required inside a container because the
  default bind address is loopback. Publish only on `127.0.0.1` or a private
  interface unless you intend to expose it.
- **Auth:** Every route except `GET /healthz` requires
  `Authorization: Bearer <token>` by default. Set `SEEKWRIGHT_API_KEY` to pin a
  shared token across restarts, omit it to generate an ephemeral key printed
  once to stderr, or pass `--no-auth` when a trusted proxy or mesh terminates
  auth in front of the container (which logs `http.auth_disabled`).
- **Host header allowlist:** Pass `--allowed-host <host:port>` (or `<host>:*`)
  for each `Host` header your proxy or clients send, or requests receive
  `421 Invalid Host header`. `GET /healthz` is exempt for readiness and
  liveness probes.
- **Config and keys:** Bind-mount your TOML at `/etc/seekwright/config.toml`
  and pass provider keys via `SEEKWRIGHT_<BACKEND>_API_KEY` environment
  variables.

---

## 3. Hardened two-role deployment (`deploy/compose/`)

Splitting an installation into separate search and fetch roles keeps provider
credentials isolated from arbitrary page fetching. The search role dials only
configured providers, while the fetch role reads caller-supplied URLs and cannot
dispatch to any search provider. Keeping provider keys out of the fetch role
ensures an exploit against page fetching cannot spend or exfiltrate search
credentials. Both role configurations below are validated automatically on
every build.

### The search role

```toml
# search.toml — the role that can search and nothing else.
permitted_providers = ["exa:free", "freeserp"]

[providers."exa:free"]
enabled = true

[providers.freeserp]
enabled = true

[fetch]
enabled = false

[agent]
enabled = false
```

### The fetch role

```toml
# fetch.toml — the role that can fetch and nothing else.
permitted_providers = []

[fetch]
enabled = true
```

### Running the Compose bundle

`deploy/compose/compose.yaml` runs both roles from the same image
(`ghcr.io/scalefold/seekwright`). Each service sits on its own bridge network
with outbound NAT and no route to the other, publishing
`${SEEKWRIGHT_PUBLISH:-127.0.0.1}:8000` for search and `:8001` for fetch:

```bash
cd deploy/compose
cp search.env.example search.env          # optional: add provider API keys (search role only)
export SEEKWRIGHT_API_KEY="replace-me"    # or put in deploy/compose/.env so both roles share one token
docker compose pull                       # or: docker compose up -d --build
docker compose up -d
```

- **Direct egress:** No proxy sits in the bundle and the binary ignores
  `HTTP_PROXY`, `HTTPS_PROXY`, and `NO_PROXY`. Host-level firewall or nftables
  rules can consume `deploy/compose/generated/` (`search-allow.txt`,
  `fetch-allow.txt`, `fetch-deny.txt`); reference Squid ACLs live in
  `deploy/compose/squid/`. In-process SSRF protection still blocks private and
  link-local addresses, `permitted_providers` caps dispatch, `[fetch] enabled`
  gates fetching, and URL validation enforces `http` and `https` URLs with no
  embedded credentials.
- **Auth:** Set `SEEKWRIGHT_API_KEY` in your shell or `deploy/compose/.env` so
  both roles (and any enabled observability profile) share one pinned token.
  Without it, each container generates an ephemeral token printed once to
  stderr.
- **GHCR visibility note:** Newly published `ghcr.io` packages stay private
  until flipped to Public in repository package settings; run
  `docker login ghcr.io` if `docker compose pull` returns unauthorized.

### Optional observability profiles

Both browser-facing observability stacks run outside the `seekwright` binary
and stay disabled by default in `deploy/compose/compose.yaml`:

- **Prometheus + Grafana (`--profile monitoring`)**: scrapes `GET /metrics`
  using `deploy/grafana/prometheus.yml` and provisions
  `deploy/grafana/seekwright-dashboard.json` on `127.0.0.1:3000` (Grafana) and
  `127.0.0.1:9090` (Prometheus).
- **Standalone companion UI (`--profile ui`)**: runs `deploy/dashboard/` on
  `127.0.0.1:8080`, proxying `GET /dashboard/data` server-side with
  `SEEKWRIGHT_API_KEY` and strict CSP/security headers (no Prometheus required).

### Optional content safety overlay (`compose.safety.yaml`)

`deploy/compose/compose.safety.yaml` layers a self-hosted prompt-injection guard
onto the two-role Compose bundle without changing `compose.yaml`, `search.toml`,
or `fetch.toml`. The companion `guard` container runs read-only as a non-root
user with `cap_drop: [ALL]` and `no-new-privileges:true`, and attaches only to
two internal Docker networks (`search-guard-net` and `fetch-guard-net`) with no
external egress. `search` and `fetch` load `search.safety.toml` and
`fetch.safety.toml` via `SEEKWRIGHT_CONFIG=/etc/seekwright/config.safety.toml`
and wait for `guard` to pass its `GET /healthz` check before starting.

#### 1. Prepare the guard image and model weights on the host

The guard service is a separate companion component. Build or pull its image
before starting the overlay, and point `SEEKWRIGHT_GUARD_IMAGE` at that image
(the overlay defaults to `seekwright-guard:local`). Model weights are never
baked into the image.

Populate a host model directory with verified ONNX files before startup. The
companion guard component ships a pinned-model fetcher; run it from that
checkout:

```bash
python3 /path/to/guard-component/scripts/fetch_model.py \
  --model-id protectai-deberta-v3-base-prompt-injection-v2 \
  --target-dir /var/lib/seekwright-guard/models/protectai-deberta-v3-base-prompt-injection-v2
```

Add `--verify` to check an existing directory against the pinned manifest
without network access. The default profile
(`protectai-deberta-v3-base-prompt-injection-v2`, Apache-2.0) writes its
verified files into the target directory, which the overlay mounts read-only
under `/models`. Set `SEEKWRIGHT_GUARD_MODELS_DIR` to the parent model
directory (the overlay defaults to `../../guard/.models`). An optional gated
profile (`llama-prompt-guard-2-22m`) requires accepting the upstream license
and exporting the model on the host before pointing `SEEKWRIGHT_GUARD_MODEL_ID`
at it.

#### 2. Start the safety overlay

```bash
cd deploy/compose
export SEEKWRIGHT_GUARD_IMAGE=seekwright-guard:local            # built from the companion guard component
export SEEKWRIGHT_GUARD_MODELS_DIR=/var/lib/seekwright-guard/models
export SEEKWRIGHT_GUARD_API_KEY="replace-with-guard-token"   # optional bearer auth for /v1/*
docker compose -f compose.yaml -f compose.safety.yaml up -d --build
```

When `SEEKWRIGHT_GUARD_API_KEY` is set, the guard enforces `Authorization:
Bearer` on `/v1/models` and `/v1/classify`, and the overlay passes the same
value as `SEEKWRIGHT_SAFETY_API_KEY` to `search` and `fetch` (unless you set
`SEEKWRIGHT_SAFETY_API_KEY` separately). `GET /healthz` stays unauthenticated
for container health checks.

#### 3. Monitor-only rollout and per-call `safety` overrides

`search.safety.toml` and `fetch.safety.toml` ship in monitor-only mode:
`default_mode = "warn"`, `on_error = "fail_open"`, and
`allow_caller_downgrade = true`. Retrieved snippets and pages are scored against
`warn_threshold` (`0.50`) and `block_threshold` (`0.85`), and high-scoring
content adds a bounded safety notice without blocking responses while you
observe false-positive rates.

Callers can pass `safety` (`off`, `warn`, `quarantine`, or `block`) on `search`,
`fetch`, and `answer` (or `--safety` on the CLI client verbs). When `[safety]`
is enabled, callers can always upgrade to a stricter mode (such as `quarantine`
or `block`). Downgrading below `default_mode` works only while
`allow_caller_downgrade = true`. Once you are ready to enforce screening on the
server, raise `default_mode` to `"quarantine"` or `"block"` and set
`allow_caller_downgrade = false`.

#### 4. Failure modes

- **`on_error = "fail_open"` (overlay default):** If the guard times out
  (`timeout_seconds = 3.0`), returns an error, or becomes unreachable,
  `seekwright` logs a `safety.error` event, adds a bounded safety notice, and
  returns the unscreened result.
- **`on_error = "fail_closed"`:** Any guard failure refuses the tool call instead
  of returning unscreened content, and aborts `answer` before the model request.
- Run `seekwright --check` against your safety config before switching to
  `fail_closed`; it verifies `GET <endpoint>/healthz` (and `GET /v1/models` when
  `SEEKWRIGHT_SAFETY_API_KEY` is set) without sending text to `/v1/classify`.
