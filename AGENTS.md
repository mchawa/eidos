project

<!-- eidos:begin agents-md sha256:f57a1554f5ae · managed by `eidos init`; edits inside this block are overwritten -->
## Eidos Living Specifications

This repo is governed by Eidos living specs in `eidos/` (or `<subproject>/eidos/` in monorepos): C4 architecture, domains, capabilities, personas, policies, design systems, and test-bound invariants.

- **Monorepos with multiple `eidos/` directories**: scope commands via `-p <subproject>/eidos` (or run inside `<subproject>`); never rely on root queries for sub-project code.
- Living specs are the single source of truth. Never write ADRs: record decisions in the owning spec's `decisions:` block and change architecture via SpecDeltas (`eidos/deltas/`).
- Once per task or subsystem, batch `eidos context -f a,b --json` (or `-c <ID>`) for owning components, `DOM-*`, `CAP-*`, `PER-*`, `POL-*`, `DS-*`/`CLT-*`, `INV-*`, `DEC-*`, and `CTR-*`; co-evolve affected layers (trust summaries for unchanged specs; read `.adoc` files directly when editing specs or needing full `DEC-*`/`INV-*` text).
- Use `eidos index` where grep is weak: cold-start orientation (`repo-map`), overloaded symbols/callers (`find-symbol`, `find-references` -> `read_file` line ranges), cross-layer impact (`blast-radius`), spec search (`index search`), and fast inner-loop tests in large suites (`affected-tests`). Use `rg` / `git grep` freely for literal strings, paths, flags, configs, docs, AsciiDoc prose, and uncommitted edits.
- Bind every invariant to a test (`test_binding: path::func`) mentioning its `INV-*` ID.
- Before finishing, run `eidos drift --uncommitted --json`, do an adversarial `git diff` review (fix every finding), and save/update team memory via `eidos memory add` (`--file`/`--from-diff`) or `eidos memory update` for corrections or non-obvious gotchas/root causes (note `MEM-*`; never personal prefs).

Load the `eidos` skill (`references/` guides for setup, specs, SpecDeltas/reviews, ops/portal, and memory) for detailed workflows.
<!-- eidos:end agents-md -->
