# Deploying seekwright

Pick the smallest shape that fits how you run it:

| Shape | When to use it |
| --- | --- |
| **Local stdio** | One user on a laptop or devbox with an MCP client. No open port, no bearer token. |
| **Single-container HTTP** | Shared/remote MCP or REST listener, or running behind a proxy/gateway (e.g. LiteLLM, Caddy, Traefik, Kubernetes). |
| **Two-role Compose (`deploy/compose/`)** | Mixing paid provider API keys with `fetch` on a shared host and wanting credential/network isolation between them. |

---

## 1. Local stdio (recommended for personal use)

`seekwright` defaults to stdio MCP when `--http` is omitted. Running the native
binary directly is safe for personal use (memory-safe OCaml, in-process
`Policy_net` SSRF vetting, no subprocesses, zero disk writes by default). If you
want OS-level isolation on top, run stdio inside Docker:

```bash
docker run -i --rm \
  --read-only \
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
  --cap-drop=ALL \
  --security-opt=no-new-privileges:true \
  -p 127.0.0.1:8000:8000 \
  -e SEEKWRIGHT_API_KEY="replace-with-strong-token" \
  ghcr.io/scalefold/seekwright:latest \
  --http --host 0.0.0.0
```

Key flags when running behind a reverse proxy, gateway (such as LiteLLM), or
orchestrator (such as Kubernetes):

- **Bind address:** `--host 0.0.0.0` is required inside a container (the default
  is loopback). Publish only on `127.0.0.1` or a private interface unless you
  intend to expose it.
- **Auth:** Every route except `GET /healthz` requires
  `Authorization: Bearer <token>` by default. Set `SEEKWRIGHT_API_KEY` to pin a
  shared token across restarts; omit it to generate an ephemeral key printed
  once to stderr; or pass `--no-auth` when a trusted proxy/mesh terminates auth
  in front of the container (logs `http.auth_disabled`).
- **Host header allowlist:** Pass `--allowed-host <host:port>` (or `<host>:*`)
  for each Host header your proxy or clients send, or requests will receive
  `421 Invalid Host header`. `GET /healthz` is exempt for readiness/liveness
  probes.
- **Config & keys:** Bind-mount your TOML at `/etc/seekwright/config.toml` and
  pass provider keys via `SEEKWRIGHT_<BACKEND>_API_KEY` environment variables.

---

## 3. Hardened two-role deployment (`deploy/compose/`)

The two configs below split one installation in half so that neither half holds
the other's secret: the search role dials only the providers you named, and the
fetch role dials whatever URL a caller names and dispatches to no provider at
all. The fetch half is the one that reads arbitrary pages, so keeping provider
keys out of it means an exploit on that side has no credential to spend, and a
reader on that side never holds one. Each block is the whole config for its
role, and the suite loads both, so a key that moves out from under a role fails
a run here rather than a deployment.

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
(`ghcr.io/scalefold/seekwright`, built from `Containerfile`). Each sits on its
own bridge network with outbound NAT and no route to the other, publishing
`${SEEKWRIGHT_PUBLISH:-127.0.0.1}:8000` for search and `:8001` for fetch:

```bash
cd deploy/compose
cp search.env.example search.env          # optional: add provider API keys (search role only)
export SEEKWRIGHT_API_KEY="replace-me"    # or put in deploy/compose/.env so both roles share one token
docker compose pull                       # or: docker compose up -d --build
docker compose up -d
```

- **Direct egress:** No proxy sits in the bundle and the binary reads no
  `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY` variables. Host-level firewall or
  nftables rules can consume `deploy/compose/generated/` (`search-allow.txt`,
  `fetch-allow.txt`, `fetch-deny.txt`); reference Squid ACLs are in
  `deploy/compose/squid/`. In-process, `Policy_net` still blocks private and
  link-local addresses, `permitted_providers` caps dispatch, `[fetch] enabled`
  gates fetching, and `Fetcher.validate_url` enforces `http(s)` with no URL
  credentials.
- **Auth:** Set `SEEKWRIGHT_API_KEY` in the shell or `deploy/compose/.env` so
  both roles (and any enabled observability profile) share one pinned token.
  Without it, each container generates an ephemeral token printed once to stderr.
- **GHCR visibility note:** Newly published `ghcr.io` packages are private until
  flipped to Public in repository package settings; run `docker login ghcr.io`
  if `docker compose pull` returns unauthorized.

### Optional observability profiles

Both browser-facing observability stacks are separate from the `seekwright`
binary and disabled by default in `deploy/compose/compose.yaml`:

- **Prometheus + Grafana (`--profile monitoring`)**: scrapes `GET /metrics`
  using `deploy/grafana/prometheus.yml` and provisions
  `deploy/grafana/seekwright-dashboard.json` on `127.0.0.1:3000` (Grafana) and
  `127.0.0.1:9090` (Prometheus).
- **Standalone companion UI (`--profile ui`)**: runs `deploy/dashboard/` on
  `127.0.0.1:8080`, proxying `GET /dashboard/data` server-side with
  `SEEKWRIGHT_API_KEY` and strict CSP/security headers (no Prometheus required).
