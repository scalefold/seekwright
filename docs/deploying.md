# Deploying the two roles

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

## Running the bundle

`deploy/compose/` is those two roles as a unit set: both run
`ghcr.io/scalefold/seekwright:${SEEKWRIGHT_TAG:-0.2.0-rc4}`, the same image built
from `Containerfile`. Each sits on its own ordinary bridge network with
outbound NAT and no route to the other, publishing
`${SEEKWRIGHT_PUBLISH:-127.0.0.1}:8000` for search and `:8001` for fetch, both
onto the container's 8000. Egress is direct: no proxy sits in the bundle, the
binary reads no proxy variables, and the sink deny list and the
lenient-versus-strict `fetch` choice are not enforced there. Those belong to the
host firewall or nftables ruleset, fed from `deploy/compose/generated/`; the
reference ACLs for a network-layer proxy are in `deploy/compose/squid/`. What
the process still enforces is `Policy_net`'s address vetting,
`permitted_providers`, the `[fetch] enabled` gate, and `Fetcher.validate_url`'s
http(s)-only scheme with its refusal of credentials in the URL.

Both roles enforce HTTP bearer authentication by default. Set `SEEKWRIGHT_API_KEY`
in the role's secret environment (never in the TOML block above) to pin a shared
token across restarts; if unset, `--http` generates an ephemeral key and prints it
once to stderr. Pass `--no-auth` explicitly if a trusted reverse proxy or mesh
terminates authentication in front of the container (which logs
`http.auth_disabled`). The token is shared by every client — it does not create
per-caller identity or a quota.

One trap the compose lane found: the `ghcr.io` packages the publishing workflow
creates are private until the repository's package visibility is set to Public.
The workflow's own smoke passes because it pulls with the token it pushed with,
while an unauthenticated `docker compose pull` fails. Either `docker login
ghcr.io` first and pull with that credential, or flip the package to public in
the repository's package settings.

## Optional observability profiles

Both browser-facing observability stacks are separate from the `seekwright` binary
and disabled by default in `deploy/compose/compose.yaml`:

- **Prometheus + Grafana (`--profile monitoring`)**: scrapes `GET /metrics` using
  `deploy/grafana/prometheus.yml` and provisions `deploy/grafana/seekwright-dashboard.json`
  on `127.0.0.1:3000` (Grafana) and `127.0.0.1:9090` (Prometheus).
- **Standalone companion UI (`--profile ui`)**: runs `deploy/dashboard/` on
  `127.0.0.1:8080`, proxying `GET /dashboard/data` server-side with
  `SEEKWRIGHT_API_KEY` and strict CSP/security headers (no Prometheus required).
