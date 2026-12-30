# Live tests

The live harness is a separate binary, `seekwright-live`, built by
`dune build @install` to `_build/install/default/bin/seekwright-live`. It is
**not** included in the container image, which ships only the server binary, so
live verification runs from a build tree or CI job rather than on a serving
host.

The full harness contract — selectors, stack construction, output format, exit
codes, and recording rules — lives in `live/README.md`. This page covers
operator usage and recorded runs.

## Running one case

```bash
dune build @install
_build/install/default/bin/seekwright-live --list          # hermetic inventory
SEEKWRIGHT_LIVE_TESTS=1 _build/install/default/bin/seekwright-live freeserp
SEEKWRIGHT_LIVE_TESTS=1 _build/install/default/bin/seekwright-live images:parallel:free
SEEKWRIGHT_LIVE_TESTS=1 _build/install/default/bin/seekwright-live fetch:local
```

Image-capable providers also have dedicated `images:<provider>` selectors
(`images:deepseek`, `images:parallel`, `images:parallel:free`, `images:scrappa`,
`images:searxng`, `images:serpapi`, and `images:serper`). Each image case runs
`search_type="image"` against that provider and checks non-empty results, valid
`http(s)` `image_url` and `url`, non-empty `title`, optional `thumbnail_url`
scheme, positive dimensions, and non-empty `source`.

Exactly one case runs per invocation, and `SEEKWRIGHT_LIVE_TESTS=1` must be set;
without it the process exits 2. There is no `all`, `*`, or empty selector, so
running a billed case always requires both setting the gate variable and naming
the case. Missing configuration skips the case with its reason and exits 0; a
broken adapter contract exits 1; a quota or rate-limit response exits 3
(inconclusive) and is never recorded as a pass.

Fixtures the harness reads from the environment (and the server does not):
`SEEKWRIGHT_SEARXNG_URL`, `SEEKWRIGHT_ALGOLIA_APP_ID`, `SEEKWRIGHT_ALGOLIA_INDEX`,
and for the agent cases `SEEKWRIGHT_AGENT_BASE_URL`, `SEEKWRIGHT_AGENT_MODEL`,
`SEEKWRIGHT_AGENT_API_KEY`, optionally `SEEKWRIGHT_AGENT_MODEL_TIMEOUT_SECONDS`.
Provider keys are read by the same adapter construction the server uses, named as
in [`../configuration.md`](../configuration.md).

## Recorded live runs

| Date | Case | Commit | Result |
| --- | --- | --- | --- |
| 2026-11-13 | `freeserp` | `9e3e4cc` | passed, 6/6 (keyless) |
| 2026-11-13 | `anysearch` | `9e3e4cc` | passed, 6/6 (keyless, POST-only endpoint) |
| 2026-11-14 | `freeserp` | `806df05` | passed, 6/6 (keyless) |
| 2026-11-14 | `anysearch` | `806df05` | passed, 6/6 (keyless) |
| 2026-11-14 | `exa:free` | `806df05` | passed, 3/3 (keyless, anonymous MCP endpoint) |
| 2026-11-14 | `parallel:free` | `806df05` | passed, 3/3 (keyless, anonymous MCP endpoint) |
| 2026-11-14 | `fetch:local` | `806df05` | passed, 5/5 (keyless read of a public page) |
| 2026-11-14 | `fetch:metadata` | `806df05` | passed, 3/3 (the cloud-metadata refusal is the assertion; no endpoint was dialed) |
| 2026-12-30 | `parallel:free` | `f9cefd2` | passed, 3/3 via `seekwright-live` plus live MCP stdio verification of both `web_search` and `image_search` on `https://mcp.parallel.ai/mcp` (keyless, anonymous) |

**No billed endpoint has a recorded live run yet.** The fetch fallbacks
(`fetch:jina`, which is keyless, and the keyed `fetch:scrappa`, `fetch:tavily`,
and `fetch:linkup`) have not run against their live endpoints, nor have the
agent cases (`agent:brief`, `agent:report`), which require an operator model
endpoint. All of these cases are built, and `Checks.verify_fetch` asserts their
page shapes (pinned offline by `live/test_live_cases.ml` so unreachable
assertion branches fail tests rather than passing vacuously). Until a gated
run is recorded, none of these cases are live-verified against their vendors.

`--check` reflects the same record at startup: enabled providers without a
recorded live run appear on its `untested` line, and a reachability probe does
not clear them. Because `exa:free`, `parallel:free`, and `freeserp` have
recorded runs, the keyless default set does not appear there.

## Recording a pass

A live run counts as evidence only once recorded per `live/README.md`
("Recording a run"): add a row to the table above, set `ocaml_live_tested` on
the corresponding `Registry` entry in the same change, and for non-provider
cases add the selector to `Cases.recorded_non_provider_runs`. Never mark a case
tested via a configuration key or after an inconclusive run.
