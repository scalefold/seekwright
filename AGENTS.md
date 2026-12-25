# AGENTS.md

Bootstrap only. `docs/vision.md` owns product scope, precedence and non-goals; the
pages named below own their facts. If this file disagrees with an owner, the
owner wins and this file is the defect to fix.

## Required reads

- `.agents/skills/ocaml/SKILL.md` before any OCaml work.
- `.agents/skills/comment-discipline/SKILL.md` before writing, reviewing or
  trimming comments.
- The `human-writing` skill (if available from the skills server) before
  editing public-facing prose in `README.md`, user-visible copy or UI strings
  in `site/static/*`, or `docs/*`. When that skill is unavailable, keep prose
  direct and active, and avoid filler adverbs, em dashes, and formulaic
  contrasts. Use US English across public prose (for example `normalized`,
  `serialized`, `honor`, `behavior`). On `site/static/*`, write for someone
  deciding whether to install and use `seekwright`: omit implementation details
  (programming language, compile-time checks, logging streams, circuit breakers,
  deployment topologies) and link to `/docs/` instead, while keeping user-facing
  CLI flags, config keys, and env vars exact. Treat `README.md` as a slightly
  more technical overview for GitHub visitors, and keep exact internal
  invariants in contributor engineering docs (`docs/dev/architecture.md`,
  `docs/dev/testing.md`, `docs/dev/container-build.md`, `docs/dev/releasing.md`,
  `lib/caps/README.md`). Repo invariants, frozen names, and
  owner facts take precedence over style edits.

## Gate

On this host, use the environment block in `.agents/skills/ocaml/SKILL.md`
("Environment"), then run all four:

```bash
dune build @fmt
dune build @install
dune runtest --force
dune build @doc
```

When `docs/`, `skills/`, or `site/` change, also run:

```bash
python3 site/build.py --check
```

`docs/dev/testing.md` owns what the gate pins and how to re-pin a golden you
meant to move. `CONTRIBUTING.md` owns the contribution workflow and PR rules.

## Where the authority lives

### User & Operator Docs (`docs/*.md`, published on `seekwright.dev`)

|Task|Owner|
|---|---|
|What the thing is, how to run it, user-facing summary|`README.md`|
|Product scope, precedence, non-goals|`docs/vision.md`|
|Configuration, flags and `--check` exit codes|`docs/configuration.md`|
|Complete annotated `config.toml` reference|`docs/reference-config.md`|
|Deployment roles and secrets|`docs/deploying.md`|
|Container runtime contract, mounts and upgrades|`docs/container.md`|
|Published binaries, images and install channels|`docs/distribution.md`|
|Outbound endpoints and egress policy|`docs/egress.md`|
|Disk, logs and privacy|`docs/privacy.md`|
|Release and disclosure caveats|`SECURITY.md`|

### Agent Consumer & Operator Skills (`skills/*/`, published on `seekwright.dev`)

|Task|Owner|
|---|---|
|Calling a running `seekwright` HTTP server from a shell or agent|`skills/seekwright/SKILL.md`|
|Installing, configuring and troubleshooting a deployment|`skills/seekwright-deploy/SKILL.md`|

### Contributor & Engineering Docs (`docs/dev/*.md`, GitHub-only)

|Task|Owner|
|---|---|
|Contribution workflow, PR rules, AI policy|`CONTRIBUTING.md`|
|Toolchain, dune, `mcp-kit` and build traps|`.agents/skills/ocaml/SKILL.md`|
|Comment rules|`.agents/skills/comment-discipline/SKILL.md`|
|Capability boundary and grants|`lib/caps/README.md`|
|Module map, library direction and egress generation|`docs/dev/architecture.md`|
|Gate pins and test suites|`docs/dev/testing.md`|
|Live evidence and recorded runs|`docs/dev/live-tests.md`, `live/README.md`|
|Container build internals, lockfile rewrite, Trivy scan and image assertions|`docs/dev/container-build.md`|
|Release engineering, `release-please` and macOS backfill|`docs/dev/releasing.md`|
|Pre-share release QA|`docs/dev/release-qa.md`|
|MCP conformance runner and scores|`test/conformance/README.md`|
|Prompt and search-format studies|`docs/dev/studies/`|
|Frozen counts and names|`tools/surface.expected`|

## Invariants that are easy to miss

- The capability boundary is compile-time: a tool declares the authority its
  operations need, `Registry.add ~grant` supplies an abstract grant of exactly
  that kind, and grants are built in `lib/factory/`. Do not forge, match open,
  or call a raw operation.
- Comments state a constraint the code cannot state. No review IDs, plan history
  or restated code.
- No line-number cites anywhere: name the symbol or the page and section.
- Logs go to stderr only; stdout is the JSON-RPC channel. Event names are
  constants, values ride named fields, and exceptions become finite
  `Log.classify_exn` constants, never tracebacks or exception objects.
- An unset field never serializes as `null`.
- An unhonorable constraint is reported in the result's `notice`, not dropped.
- Never add OCaml module/symbol names, `dune` commands, golden file paths,
  `docs/dev/` links, or maintainer release-CI mechanics to `docs/*.md` or
  `site/static/*`; place those in `docs/dev/*.md`.
- `dune-project` is the package version owner, and `release-please` owns all
  release bumps, `CHANGELOG.md`, `v*` tags, and GitHub Releases
  (`docs/dev/releasing.md`). Never modify `.release-please-manifest.json` or
  `(version …)` in `dune-project` (or other `x-release-please` version-pinned
  files) in feature/fix PRs — `ci.yml`'s `version-guard` enforces this. Write
  PR titles and commits in Conventional Commits format (`feat:`, `fix:`,
  `feat!:`, `docs:`, `ci:`, `refactor:`, `test:`, `chore:`).
- A frozen name moves by changing the code, promoting the pin and justifying the
  move in the pull request body.
