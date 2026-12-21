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
  invariants in reference docs (`docs/architecture.md`, `docs/egress.md`,
  `docs/testing.md`, `lib/caps/README.md`). Repo invariants, frozen names, and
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

`docs/testing.md` owns what the gate pins and how to re-pin a golden you
meant to move. `CONTRIBUTING.md` owns the contribution workflow and PR rules.

## Where the authority lives

|Task|Owner|
|---|---|
|Product scope, precedence, non-goals|`docs/vision.md`|
|What the thing is, how to run it, user-facing summary|`README.md`|
|Contribution workflow, PR rules, AI policy|`CONTRIBUTING.md`|
|Toolchain, dune, mcp-kit and build traps|`.agents/skills/ocaml/SKILL.md`|
|Comment rules|`.agents/skills/comment-discipline/SKILL.md`|
|Capability boundary and grants|`lib/caps/README.md`|
|Module map and library direction|`docs/architecture.md`|
|Gate pins and test suites|`docs/testing.md`|
|Live evidence and recorded runs|`docs/live-tests.md`, `live/README.md`|
|Configuration, flags and `--check` exit codes|`docs/configuration.md`|
|Image, version labels and container contract|`docs/container.md`|
|Release artifacts, binaries and channels|`docs/distribution.md`|
|Pre-share release QA|`docs/release-qa.md`|
|Deployment roles and secrets|`docs/deploying.md`|
|Outbound endpoints|`docs/egress.md`|
|Disk, logs and privacy|`docs/privacy.md`|
|Frozen counts and names|`tools/surface.expected`|
|Release and disclosure caveats|`SECURITY.md`|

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
- An unset field never serialises as `null`.
- An unhonourable constraint is reported in the result's `notice`, not dropped.
- `dune-project` is the package version owner, and `release-please` owns all
  release bumps, `CHANGELOG.md`, `v*` tags, and GitHub Releases
  (`docs/distribution.md`). Never modify `.release-please-manifest.json` or
  `(version …)` in `dune-project` (or other `x-release-please` version-pinned
  files) in feature/fix PRs — `ci.yml`'s `version-guard` enforces this. Write
  PR titles and commits in Conventional Commits format (`feat:`, `fix:`,
  `feat!:`, `docs:`, `ci:`, `refactor:`, `test:`, `chore:`).
- A frozen name moves by changing the code, promoting the pin and justifying the
  move in the pull request body.
