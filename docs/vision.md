# Vision

This document defines what `seekwright` is for, what it refuses to do, and which
goal wins when two collide. Every change steers by this page. If a proposal
conflicts with it, either the proposal is rejected or this page is updated in
the same pull request to state which goal yields and why.

## Possibilities

- **Every provider worth using behind one interface.** Search, extraction, and
  answering work as three operations regardless of which vendor answers, so a
  calling model never needs to learn vendor-specific request formats.
- **A first run with nothing to configure.** Pull the image and run a search
  with no account, API key, payment card, or config file. Without a config file,
  the server runs on the providers that answer anonymously.
- **A router the caller can afford.** When no provider is named, a search may
  pick by a declared priority (cost, quality, or task), provided it can report
  the price and the basis for its choice.
- **Answers that can be checked.** `answer` writes prose over pages the server
  retrieved and publishes only citations it verified against those pages.
- **One person can run it.** A single process with no database, no search cache,
  and no account system, observable through logs, CLI metrics, and HTTP metrics
  endpoints. Any web UI runs as a separate optional process.

## Main goals

- A fresh install searches and fetches before any configuration exists.
- Every response names the provider or fallback that served it and the price it
  declared.
- Adding or removing a vendor is configuration, not code.
- The tool and configuration surface is explicit and checked on every build.
  Tool names, provider names, and configuration keys change only deliberately,
  so unintended drift fails the build before release.
- Every `answer` citation resolves to a page this deployment retrieved.

## Diagnosis

Vendor APIs differ in shape, price, and quality, and they change over time. Free
tiers are metered, so "free" is a quota with a rate limit rather than a permanent
guarantee. A calling model cannot reliably track which vendor it is spending,
and an operator running a private proxy should not have to maintain a second
service for authentication, storage, or accounting. Calling a search API is easy;
keeping pricing, provenance, and tool contracts honest as upstream vendors
change is the real work.

## The bet

One transparent proxy over many providers beats both a single-vendor integration
and a meta-router that hides which vendor answered. The tradeoff is explicit:
the caller names a provider or inherits a declared default, and features that
require shared state (accounts, tenancy, or a search cache) stay out even when
they would be convenient.

## Precedence

Highest first. When two principles collide, the earlier line wins.

1. **A caller's explicit input beats server policy.** A named provider is
   dispatched, a named cap is honored, and a named fallback is the one tried.
   Defaults and routing fill in only what the caller left unset.
2. **What leaves the server stays safe.** SSRF bounds, redaction, and
   sanitization cannot be turned off, and no convenience option removes them.
3. **Coverage beats surface stability.** Useful providers and extraction
   endpoints are added even though they widen the name set and config surface.
   Expanding a stable name set is a deliberate decision rather than a reason to
   refuse a useful integration.
4. **Honest cost beats convenient spending.** No call bills at a price the
   caller did not allow. An unnamed search uses providers that cannot bill; a
   router that selects by cost, quality, or task is permitted only once it can
   state the price it selected.
5. **One-operator operability beats multi-user features.** There are no
   accounts, per-caller identities, per-caller quotas, tenancy, search caches,
   or stored corpora, even when that limits a shared deployment. One shared
   bearer token guards the HTTP listener by default (pinned via
   `SEEKWRIGHT_API_KEY`, ephemeral otherwise, or disabled with `--no-auth`).
   That provides access control without becoming an account system.
6. **Measurement beats judgment for a default, and a caller's explicit value
   beats both.** A default reflects measured behavior, stays configurable by the
   operator, and remains overridable per call.

## Non-goals

- **No accounts on the listener.** No sign-in, OAuth, per-caller identity, or
  per-caller quotas; one deployment serves one operator's keys. One shared
  bearer token (`SEEKWRIGHT_API_KEY`, or an ephemeral token when unset;
  `--no-auth` to opt out) guards the listener as an operator-wide access check,
  while `GET /healthz` stays unauthenticated for probes.
- **No search cache and no stored corpus.** No result cache, replayed index, or
  news/corpus database; every search reaches a provider. The opt-in `fetch` page
  cache (`fetch.cache_dir`) stores one fetched page for a short TTL to avoid
  re-downloading the same URL, and it never serves a search or outlives its TTL.
- **No inferred routing from the query.** No classifier reads the question and
  silently spends on a vendor; callers declare any task route explicitly.
- **No silent escalation to a billable rung.** Fallback walks always report
  which vendor answered and never bill unless the caller's settings allow it.
- **No model-driven retrieval loop inside the server.** `answer` cannot decide
  to run extra searches on its own; its retrieval plan is fixed and its spend is
  bounded by arithmetic.
- **No scraped search-engine HTML as providers.** Every provider requires a
  documented API endpoint and terms.
- **No egress allowlist inside the application.** Outbound network policy belongs
  to the deployment network rather than a second copy inside the binary; enabled
  providers determine which hosts the server dials, and the network layer
  enforces the rest.

## Amendment log

- **2026-10-27**: Written. Precedence settled by the maintainer: explicit caller
  input first, coverage over surface stability, one-operator operability over
  multi-user features, and a priced router kept as a future possibility.
- **2026-12-05**: Added one optional shared bearer token (`SEEKWRIGHT_API_KEY`)
  on the HTTP listener. Accounts, per-caller identity, and quotas remain
  out of scope; a single operator-wide credential is not an account system, and
  `GET /healthz` stays unauthenticated for probes.
- **2026-12-13**: Removed the embedded HTML dashboard (`GET /dashboard`) from
  the `seekwright` binary to eliminate browser-facing HTML/JS attack surface in
  the core server. JSON metrics (`GET /dashboard/data`, `GET /dashboard/metrics`),
  `[dashboard] history_path`, and `seekwright --metrics` remain; any web UI runs
  as a separate optional process.
- **2026-12-29**: Added opt-in output content safety screening (`[safety]` and
  the self-hosted companion `guard` Compose overlay). Screening classifies
  retrieved search snippets and fetched text after retrieval; it stays off by
  default, does not route queries to vendors, and does not add a model-driven
  retrieval loop, preserving explicit provider selection and fixed spend bounds.
