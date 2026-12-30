# Configuration

Everything `seekwright` reads comes from one TOML file and `SEEKWRIGHT_*`
environment variables. There is no command-line config file override, no runtime
reload, and no per-call credential passing.

This page explains how configuration keys, credentials, flags, and exit codes
behave. For a complete annotated `config.toml` template, see
[`reference-config.md`](reference-config.md).

## Where the file lives

1. `$SEEKWRIGHT_CONFIG` when set (the default path in the container image).
2. Otherwise `~/.config/seekwright/config.toml`.

A missing file is valid: the process starts on defaults (the keyless providers,
the `stdlib` reader, `fetch` enabled, agent mode off, no usage journal, and no
page cache). A file that fails to parse, or names an unknown provider or key,
fails startup and names the offending table and key.

A minimal file:

```toml
default_provider = "exa:free"   # top-level, so it must precede every table

[providers."exa:free"]
enabled = true

[providers.freeserp]
enabled = true
```

Each provider entry must be a table. Writing `[providers] exa = true` fails at
startup with `providers.exa: expected a table, found a boolean`.

Every key takes its declared TOML type. Only numeric widening is allowed: an
integer is accepted where a float is expected (`timeout_seconds = 15`), and a
whole-number float is accepted where an integer is expected
(`max_snippet_chars = 15.0`). Nothing else is coerced. Values such as
`max_snippet_chars = "400"`, `log_content = "yes"`, `enabled = "TRUE"`,
`enabled = 1`, and `max_snippet_chars = true` fail at startup with the key name
(for example `policy.max_snippet_chars: expected an integer, found '400'`).
Non-decimal TOML integers (`0x10`, `0o10`, `0b101`) and `inf` are accepted as
numbers; `nan` is rejected (`expected a number, found 'nan'`). Strings and
comments are never rewritten.

Quote flavored provider names such as `[providers."exa:free"]`, because `:` is
invalid in a bare TOML key. Quoted flavored keys are stripped of their outer
quotes on load and work identically to bare provider names.

## Credentials come from the environment only

Provider API keys are read from `SEEKWRIGHT_<BACKEND>_API_KEY`, named after the
**backend** segment. For example, `SEEKWRIGHT_EXA_API_KEY` configures keyed
`exa`, because `:` is not valid in a POSIX environment variable name. Keyless
providers such as `exa:free` never read an API key. Agent mode reads
`SEEKWRIGHT_AGENT_API_KEY`, and content safety screening optionally reads
`SEEKWRIGHT_SAFETY_API_KEY` as a bearer token for `[safety] endpoint`.

Two providers require extra settings in TOML: `algolia` reads `app_id` and
`index` from `[providers.algolia]`, and `searxng` reads `url` from
`[providers.searxng]`. Environment variables never configure `algolia` or
`searxng` endpoints.

Only three other environment variables are read:

- `SEEKWRIGHT_CONFIG`: path to the TOML configuration file.
- `SEEKWRIGHT_API_KEY`: shared HTTP bearer token (see below).
- `SSL_CERT_FILE`: custom TLS CA bundle path honored by the TLS trust store
  (see [`egress.md`](egress.md)).

## HTTP bearer authentication

The HTTP listener (`--http`) requires one operator-wide shared bearer token by
default. `SEEKWRIGHT_API_KEY` has no config-file equivalent because it is a
secret, and an empty value counts as unset.

- `SEEKWRIGHT_API_KEY` set: every HTTP route (`/mcp`, `/metrics`, the REST
  projection, and the dashboard JSON routes) requires
  `Authorization: Bearer <token>`. A missing, malformed, or mismatched token
  returns `401 Unauthorized` with `WWW-Authenticate: Bearer`.
- `SEEKWRIGHT_API_KEY` unset (default): `--http` generates an ephemeral 256-bit
  bearer token from `/dev/urandom`, enforces it on every guarded route, and
  prints it once to `stderr` (never `stdout` or structured logs). Set
  `SEEKWRIGHT_API_KEY` to pin the token across restarts.
- `--no-auth` (valid only with `--http`, and refused when `SEEKWRIGHT_API_KEY`
  is set): disables HTTP bearer authentication for trusted proxy or
  service-mesh deployments and logs the startup warning `http.auth_disabled`.
- `GET /healthz` is always unauthenticated so Kubernetes liveness and readiness
  probes need no token. It contains no secrets.
- `stdio` mode (the default when `--http` is omitted) never generates or
  requires an HTTP bearer token.

Token comparison runs in constant time, and the token never appears in logs or
error messages. Every client shares the same token; there are no per-caller
identities or quotas.

## Providers are opt-in; an empty set defaults to keyless

Three keyless providers reach their endpoints anonymously with no account, key,
or payment card: `exa:free`, `parallel:free`, and `freeserp`. A config that
enables no providers resolves to those three, and both the startup log and
`--check` report it. Enabling a keyed provider without its API key is
**startup-fatal**; enabling `searxng` without a `url` is also startup-fatal.
`anysearch` needs no key, but it is enabled only when named explicitly.

`--check` reports the *built* provider set alongside the configured set:

```
  enabled   exa:free, parallel:free, search1api
  effective exa:free, parallel:free, search1api
  built     exa:free, parallel:free
  untested  search1api is untested on this port: …
  search1api not built on this port
```

`built` lists what the process can actually dispatch. A name present in
`enabled` but missing from `built` lacked the credential needed to construct it.
`untested` lists enabled providers that have no recorded live verification
against the vendor's endpoint yet; a connectivity probe does not clear a
provider from that line.

## Search and fetch ladders

Top-level `default_provider` and `permitted_providers` control default dispatch
and the provider allowlist. `[search] fallback` and `[search] free_fallback`
define the fallback ladders, and `[search] health_*` controls the health tracker
that temporarily gates failing providers out of *fallbacks* only. Explicit
`search(provider=...)` calls are checked against the effective set
(`enabled ∩ permitted`) and never fall back to another provider. Nothing infers
a provider from the query.

Seven providers support `search(search_type="image")`: `deepseek`, `parallel`,
`parallel:free`, `scrappa`, `searxng`, `serpapi`, and `serper`. `[search]
image_default` and `[search] image_fallback` configure dedicated image routing
and are validated at startup: every named provider must be known, enabled, and
image-capable, and `image_fallback` rejects duplicates. Routing for
`search_type="image"` follows four rules:

- An explicit `provider` must be enabled, permitted, and image-capable, and
  never falls back.
- An unnamed image search dispatches to `[search] image_default` when set, and
  walks only `[search] image_fallback` on failure (never `[search] fallback`).
- When `image_default` is unset, an unnamed image search uses `default_provider`
  if it supports image search, refuses with the available image providers if
  `default_provider` is web-only, or walks enabled free image providers on an
  all-free deployment with no default. Fallbacks walk `image_fallback` when set,
  otherwise skip web-only rungs in `fallback`.
- `mode="free"` walks only permitted free image-capable providers
  (`parallel:free` and `searxng`).

For `parallel`, image search always sends an explicit upstream mode because the
vendor defaults omitted modes to its higher tier: `fast` is the default at
`$1.00` per 1k calls, and `[providers.parallel] mode = "advanced"` selects the
`$5.00` per 1k tier. Setting `[providers.parallel] cost_per_1k` overrides the
reported rate for both web and image searches.

`[fetch] primary` and `[fetch] fallback` configure page fetching and fallback
extraction. `[fetch] fallback` accepts `crawl4ai`, `jina`, `scrappa`, `tavily`,
and `linkup`, each at most once, with at most one billable entry placed last.
`[fetch] auto_fallback` is **off** by default so a failed primary fetch returns
the available fallback names instead of spending on a second vendor. Agent mode
passes `auto_fallback = true` for the pages it reads.

`[fetch] extractor` accepts **`stdlib` only**. Unsupported extractors such as
`trafilatura` fail at config load instead of waiting for the first fetch.

`[fetch] capture_dir` and `[fetch] capture_max_bytes` record locally fetched and
extracted pages for offline extractor evaluation. Each local read writes one
JSON record to `capture_dir` containing the URL, media type, status, backend
name, full extraction result, and raw bytes handed to the extractor. Only local
extractions are captured: keyed fallback answers, admitted images, and
page-cache hits are skipped. Writes are synchronous, and any record larger than
`capture_max_bytes` (default 1 GiB) is dropped without failing the read and
logged as `capture.dropped`. Leaving `capture_dir` unset disables capture. There
is no LRU eviction, so the operator sizes and rotates `capture_dir`. `--check`
reports the corpus directory and whether it can be opened; an unopenable
directory fails startup.

Two `[logging]` keys are recognized for compatibility and deliberately
**not honored**; setting either to a non-default value fails at config load:

- `logging.library_level`
- `logging.access_log`

The active `[logging]` keys (`level`, `format`, `log_content`, `log_queries`)
write to **stderr** only, keeping stdout clean for JSON-RPC over stdio.

`[fetch] cache_dir`, `[fetch] capture_dir`, and `[dashboard] history_path` are
the only keys that cause `seekwright` to write to disk. See
[`privacy.md`](privacy.md).

## Flags, combination guards, exit codes

Eleven server flags are supported: `--check`, `--live`, `--json`, `--metrics`,
`--http`, `--no-auth`, `--host`, `--port`, `--allowed-host`, `--log-level`, and
`--log-format`. Combination rules:

- `--live` is valid only with `--check`.
- `--json` is valid only with `--metrics`.
- `--no-auth`, `--host`, `--port`, and `--allowed-host` are valid only with
  `--http`.
- `--no-auth` is refused when `SEEKWRIGHT_API_KEY` is set.
- `--metrics` prints a report and exits, so it is refused alongside `--check`,
  `--live`, `--http`, `--no-auth`, `--host`, `--port`, or `--allowed-host`.

`--log-level` accepts one of seven uppercase levels (`TRACE`, `DEBUG`, `INFO`,
`SUCCESS`, `WARNING`, `ERROR`, `CRITICAL`). `--log-format` accepts `text` or
`json`. `SIGTERM` and `SIGINT` graceful shutdown apply to HTTP mode only.

| Exit | Meaning |
| --- | --- |
| 0 | Success, or an HTTP server that drained cleanly on a signal |
| 1 | Config error, refused flag combination, or startup refusal (missing key for an enabled provider, rejected key, unbuilt provider) |
| 2 | Usage error: unknown flag or verb. There is **no `--help` and no `--version`**; `seekwright --help` prints `seekwright: unknown flag --help` and exits 2 |

### `--check` dials, and `--check --live` bills

`--check` diagnoses your configuration over the network. After printing the five
provider sets (`enabled`, `effective`, `built`, `unsupported`, `untested`), it
runs a keyless, bodyless `GET` readiness probe against each built provider that
supports one, without sending any API key. The two anonymous MCP providers,
`exa:free` and `parallel:free`, have no HTTP probe and print
`no connectivity probe`; their readiness is checked during the MCP handshake at
warmup. DNS and outbound egress to your enabled providers must be reachable when
you run `--check` (see [`egress.md`](egress.md)).

`--check --live` runs **one real search per ready permitted provider**, which is
the only `--check` path that can incur charges. Each row shows the per-1k rate
from `[providers.*] cost_per_1k` (or `unbilled` for free providers).

`synthetic` is a keyed provider that prints `unbilled` because it meters against
the hourly allowance of a subscription rather than publishing a per-call price.
Until you set `[providers.synthetic] cost_per_1k`, its searches record zero
cost.

`--check` counts problems per row: an unsupported provider, a failed probe, an
unbuildable `[fetch] primary` route, an enabled `[agent]` block missing its
endpoint or model, an enabled `[safety]` block missing `endpoint` or failing its
`/healthz` probe, an uncreatable `[fetch] cache_dir`, or an invalid extractor.
When `[safety]` is enabled with `endpoint`, `--check` probes `GET <endpoint>/healthz`
(and `GET <endpoint>/v1/models` when `SEEKWRIGHT_SAFETY_API_KEY` is set) without
calling `/v1/classify`.
Two conditions print a status line without failing the exit code: a built
provider with no connectivity probe (`no connectivity probe`), and an enabled
provider missing its API key (`not built on this port`).

Keep those edge cases in mind before using `--check` as a deployment gate:

- A keyless MCP-only config (`exa:free` and `parallel:free` only) prints
  `no connectivity probe` for both, prints a `probes` line naming them, omits
  `no providers ready`, and exits **0**. That config starts and serves normally.
- When no providers are configured (the implicit keyless default of `exa:free`,
  `parallel:free`, and `freeserp`), a transient probe failure on `freeserp`
  prints `unreachable` and a `degraded` line while still exiting **0**, because
  the unprobed keyless defaults remain available.
- When an explicitly configured provider fails its build or probe, `--check`
  prints `no providers ready -- searches would fail until configured` and exits
  **1**.

Treat the server's startup verdict and `GET /healthz` as the authority on
whether the process is serving. Treat `--check`'s exit code as a check that
every configured option is supported and every explicitly configured probe
succeeded.

### Caps, agent mode, and what is not honored

`[policy]` sets three bounds on search response size and duration:
`max_snippet_chars`, `max_result_text_chars`, and `provider_timeout_seconds`.
Each result carries either `snippet` or `text`, never both. When a cap trims
text, the discarded length is logged as a `search.cap` event instead of being
added to the response.

`[agent]` is off by default (`enabled = false`). Enabling it requires
`base_url` and `model` in config plus `SEEKWRIGHT_AGENT_API_KEY` in the
environment. Because the retrieval plan is fixed and the model never chooses
extra searches, the per-call limits (`max_cost_usd`, `max_output_tokens_*`, and
`max_material_chars`) are deterministic arithmetic. `max_cost_usd` sums every
priced search and fetch fallback step executed for the call and checks the cap
after each retrieval step and once all fetched material is collected, before
sending the model request. Leaving `cost_per_1k_in` or `cost_per_1k_out` unset
leaves the model call's own cost unbounded rather than counting it as zero.

`[safety]` is off by default (`enabled = false`). Enabling it requires
`endpoint` (an `http://` or `https://` URL with a host); `SEEKWRIGHT_SAFETY_API_KEY`
is optional, and `model` is optional (at most 256 bytes). Configuration
validates `timeout_seconds` in `(0, 60]`,
`0 < warn_threshold <= block_threshold <= 1`, `chunk_chars` in `[128, 8000]`,
`chunk_overlap_chars` in `[0, chunk_chars - 1]`, `max_chunks` in `[1, 128]`,
and `max_batch_size` in `[1, 64]`. `default_mode` accepts `off`, `warn`,
`quarantine`, or `block`, `on_error` accepts `fail_open` or `fail_closed`, and
`allow_caller_downgrade` controls whether callers may request a weaker mode than
`default_mode`. `[safety]` screens text metadata only (titles, snippets, page
text, source labels, and answers); it performs no visual or NSFW image
classification.

## Client verbs

`search`, `fetch`, and `answer` also act as CLI client verbs that call a running
server's REST API (`--server`, default `http://127.0.0.1:8000`). They read no
config file, build no provider adapters, and require no provider API keys (they
send `SEEKWRIGHT_API_KEY` if set):

```bash
seekwright search "OCaml 5.3 released" --provider exa:free --max-results 5 --json
seekwright fetch https://example.com --query "status code"
seekwright answer "what changed in Dune 3.21" --depth brief
```

Each verb validates the `--server` origin and applies the system TLS trust
anchors and response size limits. Loopback addresses work for `--server`, while
the server's `fetch` tool still blocks loopback target URLs. An invalid origin
(a scheme other than `http` or `https`, or a URL with no host) exits 1 before
opening a socket; an unreachable valid origin fails with a transport error and
exits 1. Client timeouts sit above server timeouts so slow requests are cut
short by the server or caller rather than the CLI.

Client verb flags map directly to tool parameters (`--search-type`, `--recency`,
`--include-domain`, `--exclude-domain`, `--language`,
`--safe-search`/`--no-safe-search`, `--offset`, `--path`, `--structure`,
`--extra-query`, `--depth`, `--safety`), plus `--json` and `--server`.
