# Outbound egress

Every external host `seekwright` can contact is listed below, along with how
outbound connections, firewalls, and TLS certificates are handled.

## Search providers

| Name | Endpoint | Configuration / Override |
| --- | --- | --- |
| `algolia` | `https://<app_id>-dsn.algolia.net/1/indexes/<index>/query` | Derived from `[providers.algolia] app_id` and `index` |
| `anysearch` | `https://api.anysearch.com/v1/search` | Fixed endpoint |
| `deepseek` | `https://api.deepseek.com/v1/tools/search` | Fixed endpoint |
| `exa` | `https://mcp.exa.ai/mcp` | Overridable via `[providers.exa] url` |
| `exa:free` | `https://mcp.exa.ai/mcp` | Overridable via `[providers."exa:free"] url` |
| `freeserp` | `https://freeserp.ai/api.php` | Fixed endpoint |
| `linkup` | `https://api.linkup.so/v1/search` | Fixed endpoint |
| `parallel` | `https://api.parallel.ai/v1/search` | Fixed endpoint |
| `parallel:free` | `https://search.parallel.ai/mcp` | Overridable via `[providers."parallel:free"] url` |
| `querit` | `https://api.querit.ai/v1/search` | Fixed endpoint |
| `scrappa` | `https://scrappa.co/api/search-light` | Fixed endpoint |
| `search1api` | `https://api.search1api.com/search` | Fixed endpoint |
| `searxng` | Your own instance | Required: `[providers.searxng] url` |
| `serpapi` | `https://serpapi.com/search` | Fixed endpoint |
| `serper` | `https://google.serper.dev/search` | Fixed endpoint |
| `synthetic` | `https://api.synthetic.new/v2/search` | Fixed endpoint |
| `tavily` | `https://api.tavily.com/search` | Fixed endpoint |
| `tinyfish` | `https://api.search.tinyfish.ai` | Fixed endpoint |

Only providers enabled in `[providers]` are dialed, and `permitted_providers`
restricts dispatch further. A provider that is enabled but excluded from
`permitted_providers` is never dispatched.

## Fetch

`fetch` requests **whatever URL a caller passes**, so the primary route targets
the public web rather than a fixed host list. In-process SSRF protection
resolves the hostname and refuses link-local, loopback, private, multicast,
broadcast, and all other RFC 6890 special-use IP ranges before opening a socket.
`[fetch] allow_private_addresses` is the only setting that relaxes this check,
and it defaults to `false`. Redirects are re-validated at every hop up to
`[fetch] max_redirects`.

Fetch fallback providers dial fixed hosts:

| Fallback (in `[fetch] fallback`) | Host | Needs |
| --- | --- | --- |
| `crawl4ai` | Your own instance | `[fetch] crawl4ai_url`, optional `SEEKWRIGHT_CRAWL4AI_API_KEY` |
| `jina` | `https://r.jina.ai/` | Nothing (keyless) |
| `scrappa` | `https://scrappa.co/api/web-scraper` | `SEEKWRIGHT_SCRAPPA_API_KEY` |
| `tavily` | `https://api.tavily.com/extract` | `SEEKWRIGHT_TAVILY_API_KEY` |
| `linkup` | `https://api.linkup.so/v1/fetch` | `SEEKWRIGHT_LINKUP_API_KEY` |

`scrappa`, `tavily`, and `linkup` bill per request. At most one billable entry
may appear in `[fetch] fallback`, and it must appear last.

## Agent mode

When `[agent] enabled = true`, `answer` makes one HTTPS request to
`[agent] base_url` (an OpenAI-compatible chat endpoint you configure). All
search and page retrieval steps run through the search provider and fetch routes
listed above.

## Safety screening

When `[safety] enabled = true`, `seekwright` connects to the operator-configured
`[safety] endpoint` (scoped to that single internal service and bounded by
`[safety] timeout_seconds`). `--check` sends `GET /healthz` and, when
`SEEKWRIGHT_SAFETY_API_KEY` is set, `GET /v1/models` with `Authorization: Bearer`.
Classification calls send bounded JSON batches to `POST /v1/classify`. When
`[safety] enabled = false` (the default), no safety requests leave the process.

In the `deploy/compose/compose.safety.yaml` overlay, the companion `guard`
service attaches only to internal-only Docker networks (`search-guard-net` and
`fetch-guard-net`) and has no external internet egress. Downloading and
verifying model weights with the companion guard component's model fetcher is
a separate operator step on the host before startup; neither `seekwright` nor
the `guard` container downloads models at runtime.

## Client verbs

When invoked as CLI client verbs, `search`, `fetch`, and `answer` connect only
to the `--server` origin (default `http://127.0.0.1:8000`). Loopback addresses
are allowed for `--server` while the server's `fetch` tool continues to block
loopback target URLs. Client verbs read no config file, need no provider API
keys, and verify `https://` server origins against the same TLS trust anchors
used for outbound calls.

## Direct egress and firewalls

`seekwright` has **no built-in HTTP proxy support**. It ignores `HTTPS_PROXY`,
`HTTP_PROXY`, and `NO_PROXY`, resolves DNS itself, validates the resolved IP
address against its SSRF policy, and connects directly to that validated
address. The `deploy/compose/` bundle ships direct egress on standard Docker
bridge networks with no proxy container in between.

Enforce host-level egress policies in your firewall or nftables ruleset using
the pre-generated host lists under `deploy/compose/generated/`:

- `fetch-deny.txt`: sink deny list (callback services, upload sinks, tunnel
  listeners, and `metadata.*` hosts).
- `search-allow.txt` and `fetch-allow.txt`: strict allowlists for the search
  and fetch roles. Combine `fetch-deny.txt` with `search-allow.txt` and
  `fetch-allow.txt` for a strict allowlist, or use `fetch-deny.txt` alone for a
  lenient fetch policy.

If your network requires an outbound proxy, run it transparently at the network
layer (such as a transparent Squid proxy or nftables redirect) and allow the
hosts above. Reference Squid ACLs live in `deploy/compose/squid/`
(`search-allow.conf`, `fetch-lenient.conf`, and `fetch-strict.conf`) and read
the generated lists; they are not active in the default Compose bundle.

## Trust store

Outbound HTTPS verifies certificates against the operating-system CA trust
store, or the CA bundle specified by `SSL_CERT_FILE`. The trust store is loaded
once at startup so a missing CA bundle fails startup immediately with an error
naming both locations instead of failing mid-request or silently bypassing
verification. There is no option to skip TLS verification.

The container image includes `ca-certificates` for this reason. To trust a
private CA, bind-mount the CA bundle and point `SSL_CERT_FILE` at it, or build
a derived image with your CA installed via `update-ca-certificates`.
