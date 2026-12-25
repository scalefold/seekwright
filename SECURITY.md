# Security Policy

## Reporting a Vulnerability

Please report security issues privately using
[GitHub Private Vulnerability Reporting](https://github.com/scalefold/seekwright/security/advisories/new).
Do not open a public issue for anything in scope.

If you cannot use GitHub's reporting form, you may fall back to emailing
**mail@leoschwarz.com** (note that email is unencrypted unless you request an
encrypted channel first).

This is a single-maintainer project run on a best-effort basis with no formal
security program, guarantees, or bug bounty. Let us know how you would like to
be credited.

Helpful details to include:
- Steps to reproduce, expected vs. actual behavior
- Version (container image tag, GitHub Release tag, or the version in
  `dune-project` for source builds)
- The exact URL, for anything involving `fetch`

## In Scope

- **Credential leakage:** provider API keys (`SEEKWRIGHT_<NAME>_API_KEY`) or
  `fetch.crawl4ai_token` sent to a host other than their configured target, or
  appearing in logs or error messages; bypassing `SEEKWRIGHT_API_KEY` bearer
  authentication on HTTP routes (excluding `GET /healthz`).
- **Fetch / SSRF bypasses:** bypassing private/special-use IP blocking, DNS
  rebinding protection, `http(s)`-only and no-embedded-credentials URL checks,
  per-hop redirect validation (including `https` → `http` downgrades), or
  download byte/time caps.
- **Privacy leaks:** query text, URLs, or provider/page content written to logs
  when `log_queries` / `log_content` are off, or recorded in the usage journal.
  (Note: `qhash` is a correlation handle, not anonymization.)
- **Agent-mode egress:** reaching the configured agent model endpoint, its key,
  or its responses without operator configuration (`[agent] enabled = true`).
- **Capability escapes and resource exhaustion:** escaping network/filesystem
  capability confinement, or responses bypassing download, text, snippet, or
  passage caps.

See [docs/egress.md](docs/egress.md) and [docs/privacy.md](docs/privacy.md) for
the full egress and privacy boundaries.

## Out of Scope

- **Unauthenticated HTTP with `--no-auth`:** the server binds to `127.0.0.1` by
  default; `SEEKWRIGHT_API_KEY` provides a single shared bearer token (not
  per-user accounts or quotas), `--no-auth` explicitly disables bearer auth, and
  `GET /healthz` is intentionally unauthenticated.
- **Prompt injection** via fetched page content.
- **Not consulting `robots.txt`** or **not executing JavaScript** in the local
  reader.
- **Host-level egress filtering / proxy environment variables:** outbound host
  policy belongs to the deployment network (see [docs/deploying.md](docs/deploying.md)).
- **`fetch.allow_private_addresses = true`:** explicit operator opt-in for
  intranet fetches with the local reader.
- **Host compromise:** attacks requiring existing access to the host,
  environment, or config file.
- **Third-party providers:** vulnerabilities in upstream search/scrape services.

## Supported Versions

Security fixes land on `main` and are shipped in the next release. Older
releases are not backported.
