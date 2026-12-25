---
name: seekwright-deploy
description: Install, start, verify, or debug a seekwright deployment (local stdio MCP, single-container HTTP, or two-role Compose). Use when no seekwright listener answers, when the user asks to install, run, deploy, configure providers, add keys, publish a port, or register seekwright with an MCP client, or when a deployment returns 401, 421 Invalid Host header, or a provider startup error.
---

# Deploying seekwright

This skill is a procedural router and safety checklist. Do not duplicate or
invent flags/config keys from memory — read the canonical docs before making
config changes (index: `https://seekwright.dev/llms.txt`):

- Deployment shapes & Compose: `https://seekwright.dev/docs/deploying.md`
- Config, env vars, flags & exit codes: `https://seekwright.dev/docs/configuration.md`
- Complete annotated `config.toml` reference: `https://seekwright.dev/docs/reference-config.md`
- Container image, mounts & runtime contract: `https://seekwright.dev/docs/container.md`
- Pre-built binaries & releases: `https://seekwright.dev/docs/distribution.md`
- Outbound endpoints & egress policy: `https://seekwright.dev/docs/egress.md`
- Privacy, storage & metrics: `https://seekwright.dev/docs/privacy.md`
- Two-role Compose files: `https://github.com/scalefold/seekwright/tree/main/deploy/compose`

## 1. Pick the smallest shape

| Shape | Default for |
| --- | --- |
| **Local stdio** (native binary or `docker run -i --rm --read-only --tmpfs /tmp --cap-drop=ALL`) | Personal laptop/devbox MCP client — no open port, no bearer token. |
| **Single-container HTTP** (`--http --host 0.0.0.0`) | Shared/remote server, or behind a proxy/gateway (e.g. LiteLLM, Caddy, Kubernetes). |
| **Two-role Compose** (`deploy/compose/`) | Shared host mixing paid provider keys with `fetch`, isolating credentials from arbitrary page reads. |

With no config file, `seekwright` starts keyless on `exa:free`, `parallel:free`,
and `freeserp`.

## 2. Configure keys and auth safely

- **Provider keys** come only from `SEEKWRIGHT_<BACKEND>_API_KEY` env vars
  (e.g. `SEEKWRIGHT_EXA_API_KEY`) — never inside TOML. An enabled keyed provider
  with a missing env var is startup-fatal.
- **HTTP auth** is on by default (`Authorization: Bearer <token>` on every route
  except `GET /healthz`). Pin `SEEKWRIGHT_API_KEY` across restarts, let `--http`
  print a one-time ephemeral key to stderr, or pass `--no-auth` only behind a
  trusted authenticating proxy/mesh.
- **Host allowlist:** behind a proxy or non-loopback address, pass
  `--allowed-host <host:port>` (or `<host>:*`) or clients get `421 Invalid Host header`.

## 3. Verify before handing off

- **Local binary:** `seekwright --check` (exits 0 on a working keyless or keyed config).
- **HTTP / Compose:**
  ```bash
  curl -s http://127.0.0.1:8000/healthz
  ```
  For two-role Compose, also verify `http://127.0.0.1:8001/healthz` and confirm
  role isolation with authenticated `POST` calls (`Authorization: Bearer $SEEKWRIGHT_API_KEY`):
  `search` (`:8000/api/v1/fetch`) returns `404` and `fetch` (`:8001/api/v1/search`) returns `400`.

## 4. Fast failure triage

- **`401` (`WWW-Authenticate: Bearer`)** — missing or mismatched `SEEKWRIGHT_API_KEY`.
- **`421 Invalid Host header`** — add the client/proxy `Host` via `--allowed-host`; never disable the check.
- **Startup exit 1 (`missing API key(s)`)** — provider is enabled in TOML without its `SEEKWRIGHT_*_API_KEY` env var.
- **`Provider '...' is not permitted`** — absent from `permitted_providers` (expected on the `fetch` role).

## Hard rules

- **Ask before widening network exposure:** never bind/publish on `0.0.0.0` on
  the host or widen `SEEKWRIGHT_PUBLISH` without stating that remote callers can
  spend the operator's provider credits and getting confirmation.
- **Never put API keys in TOML**, in `fetch.toml`, or in the `fetch` container.
- **Never set `fetch.allow_private_addresses = true`** to silence an SSRF refusal.
- **Never hand-edit `deploy/compose/generated/`** — those egress lists are
  generated from the provider registry.
- **Never create a second `docker-compose.yml` at repo root** — use `deploy/compose/compose.yaml`.
