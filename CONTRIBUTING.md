# Contributing to seekwright

Bug reports, provider adapters, docs fixes, and code changes are all welcome.

## Getting Started

### Issues & Security

- **Bugs & features:** Open an issue on [GitHub](https://github.com/scalefold/seekwright/issues). Include `seekwright --check` output for bug reports.
- **Security:** Please follow the instructions in [SECURITY.md](SECURITY.md) instead of opening a public issue.

### Setup & Checks

Requires OCaml 5.3.0, dune ≥ 3.11, and `libgmp-dev` (no API keys needed for the default test suite):

```bash
opam install . --deps-only --with-test --with-doc -y
opam install ocamlformat.0.29.0 -y   # pinned in .ocamlformat
```

Run the CI gate before opening a PR:

```bash
dune build @fmt
dune build @install
dune runtest --force
dune build @doc
```

If you intentionally changed a golden/surface pin, run `dune runtest tools --auto-promote` and explain why in the PR. See [`docs/dev/testing.md`](docs/dev/testing.md) for test layout and [`docs/dev/live-tests.md`](docs/dev/live-tests.md) for opt-in live tests.

### Documentation changes

- Put user and operator behavior in `docs/*.md` (US English, no internal OCaml symbols, `dune` commands, golden file paths, or `docs/dev/` links).
- Put agent usage and deployment instructions in `skills/*/SKILL.md`.
- Put architecture, test harness, build, and release-CI mechanics in `docs/dev/*.md`.
- Verify docs, skills, and site changes with `python3 site/build.py --check`.

### Pull Requests

- Use [Conventional Commits](https://www.conventionalcommits.org/) for PR titles (`feat:`, `fix:`, `docs:`, `ci:`, `refactor:`, `test:`, `chore:`, `feat!:`). Never bump release versions in feature/fix PRs ([`docs/dev/releasing.md`](docs/dev/releasing.md)).
- Start the PR body with `Fixes #<N>` or `Part of #<N> - <summary>`.
- **AI-assisted PRs are welcome** — see [Using AI / Coding Agents](#using-ai--coding-agents) below.

### License

[Apache-2.0](LICENSE) (clause 5 covers submitted contributions).

## Using AI / Coding Agents

AI-assisted contributions are welcome, provided you understand, test, and stand behind the changes you submit and follow the repository's quality standards:

1. **Read [`AGENTS.md`](AGENTS.md) first** — it is the index to the repo's invariants and authoritative docs.
2. **Load the required skills before editing:**
   - [`.agents/skills/ocaml/SKILL.md`](.agents/skills/ocaml/SKILL.md) (toolchain, dune, `mcp-kit`, build traps)
   - [`.agents/skills/comment-discipline/SKILL.md`](.agents/skills/comment-discipline/SKILL.md) (comment rules)
3. **Respect the core invariants:** every module has an `.mli`, capability grants stay compile-time (`lib/caps/README.md`), no line-number cites anywhere, no secrets or raw exception objects in logs, report unhonorable constraints in `notice`, and omit unset fields instead of serializing `null`.
4. **Adding a provider:** land the docs entry, `Registry.rows` row, `lib/providers/` adapter, `test/` suite (including API-key redaction), `live/cases.ml` entry, and promoted pins together (see [`docs/dev/architecture.md`](docs/dev/architecture.md) and [`docs/dev/testing.md`](docs/dev/testing.md)).
5. **Pass the full CI gate** (`@fmt`, `@install`, `runtest --force`, `@doc`) and follow the PR title/body rules above.
