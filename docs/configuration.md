# Configuration

Everything the server reads comes from one TOML file plus `SEEKWRIGHT_*`
environment variables. There is no other configuration channel: no command-line
config, no runtime reload, no per-call credential.

The frozen list of every key, in its table, is printed by `tools/surface.ml`
and pinned in `tools/surface.expected`: **51 section keys over 6 tables, 12
per-provider keys**. `dune runtest` regenerates the manifest from the library
and diffs it against `tools/surface.expected`, so a code change without a
matching manifest update fails the build. This page explains what the keys
*do*; `tools/surface.expected` pins what they *are*.

## Where the file lives

1. `$SEEKWRIGHT_CONFIG` if set — the path the container image sets by default.
2. Otherwise `~/.config/seekwright/config.toml`.

A missing file is not an error: the process runs on defaults (the keyless
providers, the `stdlib` reader, `fetch` enabled, agent mode off, no journal, and
no cache). A file that fails to parse, or names an unknown provider or key, is
a startup failure naming the table and key.

A minimal file:

```toml
default_provider = "exa:free"   # top-level, so it has to precede every table

[providers."exa:free"]
enabled = true

[providers.freeserp]
enabled = true
```

A provider entry is a table, not a boolean: `[providers] exa = true` is refused
with `providers.exa: expected a table, found a boolean`.

Each key takes its declared TOML type. The only widening is numeric: an integer
is accepted where a float is expected (`timeout_seconds = 15`), and a
whole-number float where an integer is expected (`max_snippet_chars = 15.0`).
Nothing else is coerced. Values such as `max_snippet_chars = "400"`,
`log_content = "yes"`, `enabled = "TRUE"`, `enabled = 1`, and
`max_snippet_chars = true` fail at startup with the key name (e.g.
`policy.max_snippet_chars: expected an integer, found '400'`) rather than being
re-typed. TOML non-decimal integers (`0x10`, `0o10`, `0b101`) and `inf` are read
as numbers; `nan` is rejected (`expected a number, found 'nan'`). The literal
rewrite pass never modifies strings or comments.

`[providers."exa:free"]` must be quoted when configuring the flavoured name
itself, because a bare `exa:free` is not a valid TOML bare key.
(`Config.key_name` strips one matched pair of quotes on read so quoted flavoured
keys round-trip.)

## Credentials, and only credentials, come from the environment

`SEEKWRIGHT_<BACKEND>_API_KEY`, named for the **backend** segment: for example,
`SEEKWRIGHT_EXA_API_KEY` serves keyed `exa`, because `:` is not legal in a POSIX
variable name. Keyless names such as `exa:free` never read a key. Agent mode reads
`SEEKWRIGHT_AGENT_API_KEY`. `algolia` additionally reads `app_id` and `index`
from `[providers.algolia]`, and `searxng` reads `url` from `[providers.searxng]`
— the environment is never a source for those two (see
[`dev/live-tests.md`](dev/live-tests.md)).

Nothing else is read from the environment except three operational variables:
`SEEKWRIGHT_CONFIG` (the path above), `SEEKWRIGHT_API_KEY` (the optional HTTP
bearer token below) and `SSL_CERT_FILE`, which the `ca-certs` library honours
when locating a trust store (see [`egress.md`](egress.md)).

## HTTP bearer authentication

The HTTP listener (`--http`) is authenticated by default using one operator-wide
shared bearer token. `SEEKWRIGHT_API_KEY` has no config-file key because it is a
secret, and an empty value reads as unset.

- `SEEKWRIGHT_API_KEY` set: every HTTP route — `/mcp`, `/metrics`, the REST
  projection, and the dashboard JSON routes — requires
  `Authorization: Bearer <token>`. A missing, malformed or different credential
  answers `401 Unauthorized` with `WWW-Authenticate: Bearer`.
- `SEEKWRIGHT_API_KEY` unset (default): `--http` generates an ephemeral 256-bit
  bearer token from `/dev/urandom`, enforces it on every guarded route, and prints
  it once to `stderr` (never `stdout` or structured logs). Set `SEEKWRIGHT_API_KEY`
  to pin the token across restarts.
- `--no-auth` (only with `--http`, and refused when `SEEKWRIGHT_API_KEY` is set):
  explicitly disables HTTP bearer authentication for trusted proxy or service-mesh
  deployments, and logs the startup warning `http.auth_disabled`.
- `GET /healthz` is never authenticated, so a Kubernetes liveness or readiness
  probe needs no token. It stays secret-free.
- `stdio` mode (default, without `--http`) is unchanged and never generates or
  requires an HTTP bearer token.

The comparison is constant-time and the token never reaches a log line or an
error message. This is authentication, not an account system: every client shares
the one token, and there is no per-caller identity or quota.

## Providers are opt-in; the empty set is the keyless set

`Config.keyless_providers` comprises `exa:free`, `parallel:free`, and
`freeserp` — the names that reach their endpoint anonymously, with no account,
key, or card. A config that enables nothing resolves to those three, and both
the startup line and `--check` report it. An enabled provider whose key is
missing is **startup-fatal**; `searxng` is gated on its config `url` instead.
`anysearch` needs nothing and is still explicit-only.

What `--check` reports is the *built* set, not the configured one:

```
  enabled   exa:free, parallel:free, search1api
  effective exa:free, parallel:free, search1api
  built     exa:free, parallel:free
  untested  search1api is untested on this port: …
  search1api not built on this port
```

`built` is what the process can dispatch; a name in `enabled` but not `built`
means the credential to construct it was absent. `untested` lists enabled
providers whose live verification against the real endpoint has not run in this
build — a reachability probe does not count, and a provider leaves that line
only after a live run passes (see [`dev/live-tests.md`](dev/live-tests.md)).

## The ladders, and what is refused

`default_provider` and `permitted_providers` are top-level keys;
`[search] fallback` and `[search] free_fallback` are the two ladders;
`[search] health_*` drives the health board that gates a name out of the
*fallbacks* only. `search(provider=…)` names are checked against the effective
set (`enabled ∩ permitted`); a named provider is terminal — no ladder behind it.
Nothing infers a provider from the query.

`[fetch] primary` and `[fetch] fallback` choose the read route and its walk.
`[fetch] fallback` may name only rows in `Config.known_fetch_fallbacks`
(`crawl4ai`, `jina`, `scrappa`, `tavily`, `linkup`), each at most once, and at
most one billable name, last — the validator checks each row's declared price
rather than hard-coding a name. `[fetch] auto_fallback` is **off** by default:
a primary refusal reports the ladder rather than spending a second vendor. Agent
mode passes `auto_fallback = true` for the pages it reads.

`[fetch] extractor` accepts **`stdlib` only** (`Config.known_extractors`).
Unsupported extractors such as `trafilatura` are rejected at config load
rather than failing at first fetch.

`[fetch] capture_dir` and `[fetch] capture_max_bytes` record a corpus of locally
fetched and extracted pages for offline extractor evaluation: one JSON record
per read — containing the URL, media type, status, backend name, full extraction
result, and raw bytes handed to the extractor — written to `capture_dir`. Only
local extractions are recorded: reads answered by a keyed fallback are vendor
answers, admitted images are returned whole without extraction, and page-cache
hits are already on disk. Writes are synchronous (like page-cache writes), and a
record exceeding `capture_max_bytes` (default 1 GiB) is dropped without failing
the read, logged as a `capture.dropped` event naming the page. Unset,
`capture_dir` records nothing. There is no LRU eviction; the operator sizes and
rotates `capture_dir`. `--check` prints the corpus directory and whether it can
be opened; an unopenable directory is a startup refusal.

Two `[logging]` keys are read but deliberately **not honoured**, and setting
them to a non-default value is refused at load:

- `logging.library_level` — "there is no uvicorn here, so no uvicorn loggers to
  hold down";
- `logging.access_log` — the same reason for uvicorn's per-request line.

The remaining `[logging]` keys (`level`, `format`, `log_content`, `log_queries`)
send logs to **stderr** only, keeping stdout clear for JSON-RPC under stdio.

`[fetch] cache_dir`, `[fetch] capture_dir` and `[dashboard] history_path` are the only keys that
make this process write anything. See [`privacy.md`](privacy.md).

## Flags, combination guards, exit codes

Eleven server flags, all of them in the golden: `--check --live --json --metrics
--http --no-auth --host --port --allowed-host --log-level --log-format`. The guards:
`--live` only with `--check`; `--json` only with `--metrics`;
`--no-auth`/`--host`/`--port`/`--allowed-host` only with `--http`; `--no-auth` is
refused when `SEEKWRIGHT_API_KEY` is set; and `--metrics` is its own
mode, refused beside `--check`, `--live`, `--http`, `--no-auth`, `--host`, `--port` or
`--allowed-host` because it reports and exits. `--log-level` takes one of seven upper-case levels (`TRACE DEBUG INFO
SUCCESS WARNING ERROR CRITICAL`); `--log-format` takes `text` or `json`. Signals (SIGTERM/SIGINT) are
handled on the HTTP path only.

| Exit | Meaning |
| --- | --- |
| 0 | success, or an HTTP server that drained on a signal |
| 1 | config error, a refused flag combination, or a startup refusal (an enabled provider with no key, a refused key, an unbuilt name) |
| 2 | usage error: an unknown flag or verb. Note there is **no `--help` and no `--version`**; `seekwright --help` prints `seekwright: unknown flag --help` and exits 2 |

### `--check` dials, and `--check --live` bills

`--check` is a diagnosis, and it is a **network** operation: after printing the
five provider sets (enabled, effective, built, unsupported, untested) it runs a
keyless readiness probe against every built name that has one — a bodyless GET —
and never sends a key on that path. The two anonymous MCP rows, `exa:free` and
`parallel:free`, have no probe in this build and each prints `no connectivity
probe`: their readiness is the MCP handshake at warmup, which the probe
vocabulary cannot express. So expect DNS and egress to the providers you enabled
to work when you run it (see [`egress.md`](egress.md)).

`--check --live` then adds **one real search per ready permitted provider** — the
one `--check` path that bills. Each row carries the per-1k figure
`[providers.*] cost_per_1k` corrects, or `unbilled` for a name that cannot
charge, so probing the free half is safe and the keyed half is not free.

One keyed name prints `unbilled` without being free: `synthetic` meters its
search against the hourly allowance of the subscription its key names and
publishes no per-call price, so its row fixes no figure and the operator's
`[providers.synthetic] cost_per_1k` is the only one. Until that is written, the
search it bills is recorded at zero.

The exit code counts problems per row: an unsupported provider, a failed probe,
an unbuildable `[fetch] primary` route, an enabled `[agent]` block missing its
endpoint or model, an uncreatable `[fetch] cache_dir`, or a missing extractor.
Two rows are deliberately **not** counted: a built provider with no connectivity
probe (a gap in diagnosis rather than a config fault), and an enabled provider
that could not be built for lack of an API key. Both print a row —
`no connectivity probe` and `not built on this port` respectively — and neither
moves the exit code. **Before using `--check` as a deployment gate**: a
keyless MCP-only deployment (`exa:free` and `parallel:free` only) prints
`no connectivity probe` for both, prints a `probes` line naming them, omits
`no providers ready`, and exits **0** — the same config boots and serves.
Similarly, when no providers are explicitly configured (the implicit keyless
default set of `exa:free`, `parallel:free`, and `freeserp`), a transient probe
failure on `freeserp` prints `unreachable` and a `degraded` line while still
exiting **0** because the unprobed keyless defaults remain available.
`no providers ready -- searches would fail until configured` and exit 1 still
fire whenever an explicitly configured provider fails its build or probe:
`test/check_unreachable.expected` (a probed name found down) and
`test/check_probe_gap.expected` (an unprobed built name beside an explicitly
configured probed name found down) pin both cases against a closed loopback
port. The startup verdict and `GET /healthz` are the authority on whether the
process serves; treat `--check`'s exit code as "the config names something the
binary cannot honour, or an explicitly configured probe failed".

### Caps, agent mode, and what is not honoured

`[policy]` holds the three figures that bound a response's size and duration:
`max_snippet_chars`, `max_result_text_chars` and `provider_timeout_seconds`. A
result carries `snippet` **or** `text`, never both, and the length a cap
discarded rides its own `search.cap` log event rather than the response.

`[agent]` is off by default (`enabled = false`). Turning it on needs the model's
`base_url` and `model` in config and `SEEKWRIGHT_AGENT_API_KEY` in the
environment; the retrieval plan is fixed and the model never chooses what gets
searched, so the per-call ceiling (`max_cost_usd`, the `max_output_tokens_*` and
`max_material_chars` figures) is arithmetic, not accounting. It counts every priced
figure the journal holds for the process — search money and the money a fetch
fallback charged for a page — and it is checked after each retrieval step and again
once the material has been read, which is the last point where a billed page can
still stop the model call. A model call whose `cost_per_1k_in`/`cost_per_1k_out`
rates are unset bounds as nothing rather than as zero spend. Agent mode
enforces its fixed plan, required citations, and budget arithmetic above.


## Client verbs

`search`, `fetch`, `answer` are also client verbs that call a deployment's REST
projection (`--server`, default `http://127.0.0.1:8000`). They read no config,
build no provider and need no key:

```bash
seekwright search "OCaml 5.3 released" --provider exa:free --max-results 5 --json
seekwright fetch https://example.com --query "status code"
seekwright answer "what changed in Dune 3.21" --depth brief
```

Each verb builds an endpoint-scoped `Net` grant for the `--server` origin through
`Factory.grant_of_endpoint` — the same funnel every other outbound call uses —
which provides the TLS configuration, system trust anchors, and response ceiling.
Because an endpoint grant pins a name rather than an address class, the CLI can
dial `127.0.0.1` while `fetch` still refuses loopback URLs. An invalid origin (a
scheme other than `http` or `https`, or a URL with no host) is refused before a
socket opens with exit 1; a valid origin that is unreachable fails
with a transport error and exit 1. Because these verbs read no config, their
timeout sits above any configured server timeout, so slow deployments are cut
short by the server or the caller rather than the client.

Their flags are the tool parameters one-for-one (`--recency`,
`--include-domain`, `--exclude-domain`, `--language`,
`--safe-search`/`--no-safe-search`, `--offset`, `--path`, `--structure`,
`--extra-query`, `--depth`), plus `--json` and `--server`.
