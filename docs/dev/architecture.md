# Architecture

One dune workspace holds two packages: `mcp-caps` (the capability layer) and
`seekwright` (the server). Library direction is fixed: `mcp-caps` →
`seekwright` → `seekwright.providers`, `seekwright.fetch`, `seekwright.factory`,
`seekwright.cli`, with `seekwright.text` and `seekwright.wire` as the
stdlib-only floor both big libraries link, and `seekwright.time` under
`seekwright`, its adapters and the CLI. A factory that builds adapters
cannot live in `lib/`; it would close the cycle. `mcp-caps` never depends back on `seekwright`,
which is what keeps dropping the layer a `seekwright`-side change.

This table is the module map to consult before changing code. Each row names the
owner of the behaviour, not a complete inventory of its files.

|Path|Role|
|---|---|
|`lib/caps/`|package `mcp-caps`, wrapped as `Mcp_caps`: `authority` (the `'caps` GADT, `Fs`/`Net` operations, `of_confinement`), `policy` / `policy_fs` / `policy_net` (the confinement decisions, never the grants), `tool`, `registry` (`add ~grant` — the one place a grant meets a tool), `controls_raw` (no `.mli`), `event`, `error`, `server` (the only module that knows mcp-kit: `Mcp_caps.Server.of_registry` folds a `Registry.t` into an `Mcp_kit.Server.t`). `lib/caps/dune` keeps `policy_fs` and `controls_raw` in `private_modules`, so the raw-bounds record has no name outside the library|
|`lib/router.ml`|the routing decisions, stdlib-only by machine check: which name serves, `search_type` (`Web` or `Image`) resolution (`image_default`, `image_fallback`, `Incapable` rung status), the free walk, the fallback rungs, the refusal sentences|
|`lib/model.ml`, `lib/wire/`|the wire records and their `Yojson` encoders (the absent-field rule); `wire/page.ml` is the page and image record both halves of the fetch path speak|
|`lib/text/`|package `seekwright.text`: `Utf8` — every length cap and offset in the tree counts codepoints, not bytes — and `Repr`, the quoting that keeps scraped text from fabricating a log record|
|`lib/time/`|package `seekwright.time`: civil-date arithmetic, the third stdlib-only library|
|`lib/auth.ml`|the optional HTTP bearer token: constant-time comparison, header parsing, and the enabled/disabled decision|
|`lib/sanitize.ml`|the U+200B escape pass on text that leaves the proxy: reversible, idempotent, byte-faithful|
|`lib/config.ml`|TOML config and every key of the frozen surface; credentials from `SEEKWRIGHT_*` env only; an enabled name without its key is startup-fatal; `[search] image_default`/`image_fallback` startup validation; the vocabulary lists (`known_providers`, `free_providers`, `keyless_providers`, `image_providers`, `known_fetch_fallbacks`, `known_extractors`)|
|`lib/provider.ml`, `lib/providers/`|`lib/provider.ml` lives in `seekwright` and owns the adapter contract (`module type S` including `supports_images`, `Provider.Net` as the HTTP seam, `map_image_records`, the constraint report, the caps); `lib/providers/` is package `seekwright.providers` (linking `seekwright`) with sixteen adapters over eighteen names (seven image-capable: `deepseek`, `parallel`, `parallel:free`, `scrappa`, `searxng`, `serpapi`, `serper`), and `mcp_client.ml` is the narrow streamable-HTTP MCP client `exa:free` and `parallel:free` use|
|`lib/engine.ml`, `lib/health.ml`, `lib/usage.ml`|execution around the routing decisions, the circuit-breaker board (the first attempt of any search is never gated, and the board gates fallbacks only), the in-memory aggregate and the append-only JSONL journal|
|`lib/fetch/`|package `seekwright.fetch`: `fetcher` behind the SSRF-validated `Net` grant, `remote_target`, `extractor` (the backend contract and the shared plumbing) + `extract_stdlib` (the one backend this build can construct), `extract_pool` (bounded worker domains), `fallback` + the five `fallback_*` readers, `jsondoc`, `tabledoc`, `page_cache`, `capture` (the opt-in corpus of what the local reader read)|
|`lib/factory/`|package `seekwright.factory`: the `Factory` façade (`build_providers`, `build_fetch_stack`, `build_app`, `grant_of_endpoint`) whose signature is `include module type of` over `providers_build`, `verdict`, `fetch_stack`, `app` — those four own their own types and contracts, and the façade re-types nothing; `grants` is the one sealed module and `grants.ml` the single funnel every served grant goes through; `Registry.rows` is one declarative row per name — endpoint, credential, cost model, `supports_images`, `image_pricing` (`Same_as_web` or `Mode_rates`, used by `parallel` for `$1/1k` `fast` vs `$5/1k` `advanced` image search), and live status|
|`lib/agent.ml`|agent mode: the fixed retrieval plan and **exactly one** model call; the model writes prose, never drives retrieval|
|`lib/server.ml`|the audit surface (`Server.registry`: one `Registry.add` per tool with its grant named), the three tools, both transports, `/healthz`, the JSON metrics endpoints (`/dashboard/data`, `/dashboard/metrics`), the REST projection, the Host allowlist (re-applied per request on a keep-alive `/mcp` connection, since `mcp-kit` owns `Origin` only), and the drain|
|`lib/cli/`|package `seekwright.cli` (`Cli_flags`, `Cli_check`, `Cli_client`, `Cli_extract`, `Cli_metrics`, `Cli_serve`): the decisions and reports, each taking its input and its network as arguments — no module here writes a stream or calls `exit`|
|`lib/log.ml`, `lib/prompts.ml`, `lib/http_head.ml`, `lib/version.ml`|dotted event names on stderr; the embedded model-facing prose; the request/response byte ceilings; the generated version module|
|`bin/main.ml`|flag parsing, the CLI dial grant opened for `--server`, the `Factory.build_app` call, `Server.mcp_server`, transport dispatch, and exit status; its `dune` also carries the stdio smoke and the `--check` report pins|
|`test/`|the suites, one per module it exercises; `support/` (`Test_support`, `Binary_harness` — the one copy of each helper), `test_properties.ml` (QCheck properties), `should_not_compile/`, `log_guard/`, `conformance/`, `corpus_html/`, `fetch_support/`|
|`live/`|`seekwright-live`: the explicit live runner, its case inventory (`Cases`), its per-case assertions (`Checks`) and its own hermetic suite|
|`tools/`|tree-reading instruments: `surface.ml` (the frozen manifest), `resources.ml` (the prose pins), `egress_lists.ml` (the deployment's host lists), `extract_bench/` (the extraction corpus bench and its digests)|
|`docs/`|user and operator documentation published on `seekwright.dev`|
|`docs/dev/`|contributor and maintainer engineering docs (architecture, testing, live tests, container build internals, releasing, release QA, studies)|
|`deploy/compose/`|the two-role unit set: `compose.yaml`, one config per role, the egress inputs under `egress/`, the rendered lists under `generated/`, reference Squid ACLs under `squid/`|
|`examples/`|four runnable servers, the layer's own audit surface: `echo.ml` (mcp-kit directly with no capability layer), `caps_echo.ml` (the same tool registered through `mcp-caps`, no power), `read_source.ml` (a filesystem grant), `gated_search.ml` (a network grant)|
|`skills/`|the operator-facing agent skills (`seekwright`, `seekwright-deploy`); the engineering skills are under `.agents/skills/`|

The capability boundary is the audit surface. A grant has no constructor outside
`mcp-caps`'s policy functions, so a test cannot hand-wire an I/O-capable app; it
builds the app through the factory and injects at the seam instead. [`lib/caps/README.md`](../../lib/caps/README.md)
owns that contract, and `test/should_not_compile/` pins the refusals.

## Egress host generation

Every outbound endpoint documented in [`../egress.md`](../egress.md) is defined
in `lib/providers/`, `lib/fetch/fallback*.ml`, or `lib/factory/registry.ml`, and
the same rows drive `--check --live` probes and `seekwright-live --list`:

- **Provider hosts:** declared in `Registry.rows` and provider modules
  (`Algolia.endpoint_of_deployment` derived from `[providers.algolia] app_id`
  and `index`, `Anysearch.endpoint`, `Exa.default_uri` for `exa`/`exa:free`,
  `Freeserp.endpoint`, `Linkup.endpoint`, `Parallel.endpoint`,
  `Parallel.mcp_uri` for `parallel:free`, `Scrappa.endpoint`, `Serper.endpoint`,
  `Synthetic.endpoint`, `Tavily.endpoint`, `Tinyfish.endpoint`, registry rows
  for `deepseek`, `querit`, `search1api`, `serpapi`, and required config `url`
  for `searxng`).
- **Generated firewall lists:** `tools/egress_lists.ml` renders
  `deploy/compose/generated/search-allow.txt` from `Registry.rows` and
  `fetch-allow.txt`/`fetch-deny.txt` from `Config.known_fetch_fallbacks` plus
  the operator files in `deploy/compose/egress/`. The `dune runtest` rules in
  `tools/dune` diff each committed file against a fresh render so an
  out-of-sync endpoint fails the suite. Never edit `deploy/compose/generated/`
  by hand; refresh with `dune runtest tools --auto-promote`.
- **Network vetting and client dial grants:** `Policy_net` resolves hostnames
  and refuses link-local, loopback, private, multicast, broadcast, and other
  RFC 6890 special-use addresses before a socket opens
  (`Policy_net.special_use`, widened only when `[fetch] allow_private_addresses`
  is enabled), re-vetting redirects up to `[fetch] max_redirects`. Because
  `Policy_net` connects directly to the vetted address, the process ignores
  `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`. Client verbs (`search`, `fetch`,
  `answer` against `--server`) instead build an endpoint-scoped grant via
  `Policy_net.endpoint_of_uri` and `Factory.grant_of_endpoint`, pinning the
  destination by name rather than address class so loopback is dialable for
  `--server` while still refused by `fetch`.
- **TLS and trust store:** TLS uses `tls-eio` with `x509`, and trust anchors
  come from `ca-certs` (the OS store or `SSL_CERT_FILE`). The store is loaded
  once when the network grant is constructed, making a missing trust store a
  startup failure rather than a handshake error, with no accept-any path and no
  per-call pin.
