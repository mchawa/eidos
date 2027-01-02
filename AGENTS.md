project

<!-- eidos:begin agents-md sha256:2b6694d2fcf8 · managed by `eidos init`; edits inside this block are overwritten -->
## Eidos Living Specifications

This repo uses Eidos living specs in `eidos/` (or `<subproject>/eidos/` in monorepos): C4 architecture, domains, capabilities, personas, policies, security scope (`SEC-*`), design systems, and test-bound invariants.

- **Monorepos with multiple `eidos/` directories**: scope commands via `-p <subproject>/eidos` (or run inside `<subproject>`); never rely on root queries for sub-project code.
- Living specs are the single source of truth. Never write ADRs: record decisions in owning `decisions:` blocks and change architecture via SpecDeltas (`eidos/deltas/`).
- Once per task/subsystem, batch `eidos context -f a,b --json` (or `-c <ID>`) for owning specs, `DOM-*`, `CAP-*`, `PER-*`, `POL-*`, `SEC-*`, `DS-*`/`CLT-*`, `INV-*`, `DEC-*`, and `CTR-*`; co-evolve affected layers (trust summaries for unchanged specs; read `.md` files directly when editing or needing full `DEC-*`/`INV-*` text).
- Use `eidos index` where grep is weak: orientation (`repo-map`), overloaded symbols/callers (`find-symbol`, `find-references` -> `read_file` ranges), impact (`blast-radius`), spec search (`index search`), and fast test selection (`affected-tests`). Use `rg` / `git grep` freely for literal strings, paths, flags, configs, docs, prose, and uncommitted edits.
- Bind every invariant to a test (`test_binding: path::func`) mentioning its `INV-*` ID.
- Before finishing, run `eidos drift --uncommitted --json`, audit `git diff` adversarially via `eidos context --envelope --uncommitted --json` (`eidos/security.md`, `TB-*` citations, non-blocking `[ENVELOPE-CHALLENGE]`), fix material findings, and save/update team memory via `eidos memory add` (`--file`/`--from-diff`) or `eidos memory update` for corrections/gotchas (note `MEM-*`; no personal prefs).

Load `eidos` for core workflows; load specialized `eidos-*` skills only when their task applies.
<!-- eidos:end agents-md -->
