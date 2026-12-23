---
type: delta/mutation
id: DLT-2026-227-SPLIT-CLIWORKSPACE-SPEC-ROOT-953D
title: "Split CliWorkspace spec_root and target_dir and Harden Path, Glob, Parser, and Contract Parity"
status: applied
intent:
  kind: enabler
  motivation: "Resolve conflated workspace/path/glob responsibilities in the CLI and context chokepoints plus duplicated AsciiDoc fence-stripping and contract-parity gaps (15 verified functional bugs across CLI/workspace, context slicing, spec/contracts, and lifecycle root/symlink helpers) while preserving strict property-fuzz idempotence, <1,200 LOC decomposed module caps, and zero backwards-compatibility regressions."
mutations:
  - operation: modify
    target: CMP-CLI-APP
    details: "Split CliWorkspace in src/eidos/cli/_workspace.py into explicit spec_root (governing living spec root, assigned to eidos_dir for workspace-level commands) and target_dir (optional scoped subdirectory used strictly by eidos validate <subdir>), preserving un-dereferenced raw_eidos_dir and custom/rootless spec dir semantics; gate resolve_cli_eidos_dir child eidos/ early-return on has_eidos_markers or eidos.yaml so non-spec folders like src/eidos/ are never hijacked; expand brace globs before monorepo hint routing and prefix stripping in _workspace.py/_shared.py; preserve <glob>/.. and contained intra-repo lexical symlink paths; document CliWorkspace.spec_root and CliWorkspace.target_dir in == Public Surface; and record DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT"
      body:
        contains:
          - "CliWorkspace.spec_root"
          - "CliWorkspace.target_dir"
          - "DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Extend normalize_repo_rel_path in src/eidos/core/workspace/project_paths.py (preserving exact identity re-export on project.py under INV-DECOMPOSED-CORE-PIPELINE-FACADES) with preserve_contained_symlinks: bool = False (handling both relative and absolute input paths while verifying containment under repo_root) and glob-aware '..' refusal gated strictly on wildcard globs, character-class brackets, and brace groups (never literal [id] or [...slug] route segments) so INV-BOUNDARY-PARSER-PROPERTY-FUZZING idempotence holds."
    expect:
      body:
        contains:
          - "preserve_contained_symlinks"
          - "normalize_repo_rel_path"
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
    details: "Enforce strict four-stage --file seed normalization ordering in src/eidos/core/index/context/resolve.py and context/globs.py (expand braces -> reject `<glob>/..` -> validate containment -> preserve contained lexical symlink lookup key) so `<glob>/..` traversal guards cannot be bypassed and intra-repo symlink source_path ownership lookups resolve consistently with blast-radius."
    expect:
      body:
        contains:
          - "preserve_contained_symlinks"
          - "`<glob>/..`"
  - operation: modify
    target: CMP-SPEC-PARSER
    details: "Expose canonical strip_asciidoc_fenced_blocks(text: str) -> str in src/eidos/core/spec/parser.py stripping matched ----, ...., ++++, ```, and ~~~ verbatim/fenced blocks (with CommonMark >= closing fence lengths), becoming the single AsciiDoc block-stripping chokepoint shared with CMP-CONTRACT-PARITY-VALIDATOR and CMP-ARCHITECTURE-BOUNDARY-VALIDATOR."
    expect:
      body:
        contains:
          - "strip_asciidoc_fenced_blocks("
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Bump CAP-LIVING-SPEC-ENGINE from 1.34.0 to 1.35.0 and bind INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT."
    expect:
      frontmatter:
        version: "1.35.0"
        technical.invariants.id:
          - "INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT"
      body:
        contains:
          - "INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT"
  - operation: add
    target: INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT
    details: "Bind INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT on CAP-LIVING-SPEC-ENGINE to tests/test_cli_workspace_spec_root_guardrail.py::test_inv_cli_workspace_spec_root_and_containment."
    expect:
      frontmatter:
        rule: "spec_root"
        test_binding: "tests/test_cli_workspace_spec_root_guardrail.py::test_inv_cli_workspace_spec_root_and_containment"
vcs:
  branch: fix/dlt-2026-227-cliworkspace-spec-root
  base_commit: b18b58d60a555eca1a6ad2ae623d860992ab4c7f
---
# SpecDelta: Split CliWorkspace spec_root and target_dir and Harden Path, Glob, Parser, and Contract Parity

## Problem Statement

A full-codebase functional bug hunt uncovered **15 independently reproduced bugs** across CLI workspace resolution, path/glob normalization, AsciiDoc fence stripping, lifecycle root/symlink helpers, and contract parity:

1. **Conflated `CliWorkspace.eidos_dir` & non-spec `eidos/` hijacking**:
   * `resolve_cli_eidos_dir` returns any bare child directory named `eidos/` without checking `has_eidos_markers` or `eidos.yaml`, hijacking non-spec directories like `src/eidos/` inside Eidos's own repo (`eidos validate src` returns `0` docs / `is_clean: true`; `eidos index sync -p src` writes `src/eidos/.cache/index.db`).
   * Passing a spec subdirectory (`-p eidos/architecture`) loads `eidos/eidos.yaml` from `spec_root` but leaves `ws.eidos_dir = eidos/architecture`, causing `eidos doctor`, `eidos context`, `eidos index affected-tests`, and `eidos config init` to spawn stray `eidos/architecture/.cache/index.db` caches or `eidos/architecture/eidos.yaml` files.
   * Brace-glob `--file` hints (`services/{billing,payments}/src/app.py` and `{services/billing/src/a.py,services/billing/src/b.py}`) bypass monorepo multi-subproject guardrails and break sub-project prefix stripping.
2. **Premature normalization & symlink dereferencing in `normalize_repo_rel_path` / `context/resolve.py`**:
   * Calling `normalize_repo_rel_path` *before* glob validation collapses `<glob>/..` (bypassing `context/globs.py`'s security guard) and corrupts `{a/b,c/d}/..` brace globs into unbalanced braces.
   * Dereferencing contained intra-repo symlinks (`alias_pkg/link.py -> real_pkg/mod.py`) discards the lexical key indexed under `preserve_symlink=True`, returning empty context slices (`components: []`) where `blast-radius` succeeds.
3. **Duplicated AsciiDoc fence stripping, lifecycle root/symlink bugs & contract parity gaps**:
   * `contracts/schema.py:strip_fenced_code_blocks` misses `....`, `++++`, and `~~~` blocks handled by `CMP-SPEC-PARSER`.
   * `AuditEngine(eidos_dir=...)` (`eidos delta audit`) and `ChangelogGenerator(eidos_dir=...)` blindly use `eidos_dir.parent` instead of `resolve_spec_and_repo_roots`, escaping above `repo_root` when specs live at repo root and silently missing active tombstone leaks.
   * `create_spec` omits ambient stops (`cwd`, `home`, `tempdir`) and `/tmp`/`/var`/`/etc` mount exemptions enforced by `validate_contained_path` and `create_delta`.
   * Contract parity bugs: nested Click `add_command` orphan key in `contracts/cli_python.py`; `--flag=value <positional>` eaten by lookahead in `contracts/cli.py`; unrelated `match`/`switch` cases harvested in `contracts/source_rpc.py`; Rust `#[cfg(test)]` and private `mod` traits leaked in `contracts/source_parity.py` / `source_cli.py`; reverse table-row unconditional `continue` skipping prefixed backtick phantoms in `contracts/schema.py` / `parity.py`; and T-SQL `CREATE OR ALTER` missed in `contracts/dsl_parsers.py`.

## Proposed Specification Changes

### 1. Explicit `CliWorkspace.spec_root` vs. `target_dir` & Marker-Gated Discovery (`CMP-CLI-APP`, `DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT`)
- Extend frozen `CliWorkspace` (`src/eidos/cli/_workspace.py`, strictly `< 1,200` LOC; `_shared.py` strictly `< 800` LOC) with `spec_root: Path` and `target_dir: Path`:
  * Workspace-level commands (`doctor`, `context`, `config`, `index`, `spec create/list/show/delete`, `delta`, `memory`, `portal`) operate on `ws.spec_root` (`ws.eidos_dir == ws.spec_root`), eliminating stray subdirectory `.cache/index.db` and `eidos.yaml` artifacts.
  * `eidos validate <subdir>` (`spec_commands.py`) validates `ws.target_dir` while enforcing symlink containment on the raw `target_dir` (e.g. rejecting `eidos/sym_arch -> /outside`).
  * Preserve un-dereferenced `ws.raw_eidos_dir` (for `test_bug_hunt_v44_workspace_cli.py:312-313`) and rootless/custom spec directory resolution (`test_cli_hostile_workspace_matrix.py:504-527`).
  * Document qualified `CliWorkspace.spec_root` and `CliWorkspace.target_dir` under `== Public Surface` in `eidos/architecture/components/cli-app.adoc` (matching `surface_validator.py`'s dataclass `AnnAssign` indexing).
- Update `resolve_cli_eidos_dir` so a bare child `eidos/` directory early-returns only when `child_eidos` is a symlink/loop, `has_eidos_markers(child_eidos)`, or `(child_eidos / CONFIG_FILENAME).is_file()` (falling back to `.git` root checks and empty `child_eidos` only after `.spec/`/`specs/` and ancestor scans).
- Expand brace groups via `expand_brace_globs` in `resolve_hint_eidos_dirs` / `resolve_cli_eidos_dir` and strip sub-project prefixes across each brace branch in `normalize_cli_repo_paths`.

### 2. Four-Stage Path/Glob & Contained-Symlink Normalization (`CMP-PROJECT-RESOLVER`, `CMP-TIERED-CONTEXT-COMPRESSOR`)
- Update `normalize_repo_rel_path` in `src/eidos/core/workspace/project_paths.py` (exact identity on `project.py` under `INV-DECOMPOSED-CORE-PIPELINE-FACADES`):
  * Add `preserve_contained_symlinks: bool = False`: verify that every symlink target stays strictly contained inside `repo_root`, returning the contained lexical repo-relative path for **both** relative (`project_paths.py:336-365`) and absolute (`project_paths.py:275-306`) inputs.
  * Refuse lexical `..` collapsing across wildcard globs (`has_wildcard_glob`), character-class brackets (`is_char_class_bracket_segment`), and `{...}` brace groups while **never** rejecting literal Next.js/SvelteKit `[id]` / `[...slug]` segments, preserving strict idempotence and `//`-free POSIX output required by `INV-BOUNDARY-PARSER-PROPERTY-FUZZING` (`tests/test_boundary_property_fuzz.py:234-324`).
- Enforce strict four-stage ordering in `src/eidos/core/index/context/resolve.py` (`< 1,200` LOC) and `context/globs.py`: *expand braces -> reject `<glob>/..` -> validate containment -> preserve contained lexical symlink lookup key*, documenting `` `<glob>/..` `` (backticked for `INV-ASCIIDOC-ZERO-WARNING-HYGIENE`) in `eidos/architecture/components/tiered-context-compressor.adoc`.

### 3. Single AsciiDoc Block-Stripping Chokepoint, Lifecycle Root/Symlink & Contract Parity Fixes (`CMP-SPEC-PARSER`, body-only updates in `contracts/*`, `lifecycle/*`, `cli/*`)
- Add `strip_asciidoc_fenced_blocks(text: str) -> str` to `src/eidos/core/spec/parser.py` handling matched `----`, `....`, `++++`, `` ``` ``, and `~~~` blocks (with CommonMark `>=` closing fence lengths), and list it in `CMP-SPEC-PARSER` `== Public Surface`.
- Keep `strip_fenced_code_blocks` in `src/eidos/core/spec/contracts/schema.py` `(body-only; no spec mutation)` as a thin delegation wrapper to `parser.strip_asciidoc_fenced_blocks` (preserving direct imports from `surface_validator.py` and tests).
- Fix contract parity & lifecycle defects strictly with private `_`-prefixed helpers `(body-only; no spec mutation)`:
  * **LOC Budget Discipline (`MAX_DECOMPOSED_LOC = 1200`)**: `contracts/cli_python.py` is currently 1,183 LOC (16 lines headroom). Place shared Click parent-walk / sibling-group resolution helpers in `contracts/cli_lazy.py` or `contracts/cli.py` (515 LOC) so `cli_python.py` stays strictly `< 1,200` LOC.
  * Guard `--flag=value <positional>` with `"=" not in t` in `contracts/cli.py`; restrict JSON-RPC `match`/`switch` extraction to `method` subjects in `contracts/source_rpc.py`; filter Rust `#[cfg(test)]` / private `mod` items in `contracts/source_parity.py` and `contracts/source_cli.py`; fall through to `backtick_re` on non-matching reverse table cells in `contracts/schema.py` and `contracts/parity.py`; accept T-SQL `CREATE OR ALTER` in `contracts/dsl_parsers.py`.
  * Derive `repo_root` via `resolve_spec_and_repo_roots(eidos_dir)` in `AuditEngine.__init__` (`lifecycle/audit.py`) and `ChangelogGenerator.__init__` (`lifecycle/changelog.py`), pass `repo_root=ws.repo_root` from `delta_audit_cmd` (`cli/delta_commands.py`), and delegate `create_spec` (`lifecycle/scaffolder.py`) ancestor symlink checks to `validate_contained_path`.

### 4. Capability Invariant (`CAP-LIVING-SPEC-ENGINE` `1.35.0`, `INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT`)
- Bind `INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT` (`tests/test_cli_workspace_spec_root_guardrail.py::test_inv_cli_workspace_spec_root_and_containment`) covering all 15 bugs, `INV-BOUNDARY-PARSER-PROPERTY-FUZZING` literal-bracket idempotence, and `> 90.0%` per-file statement coverage (`POL-STATEMENT-TEST-COVERAGE`).

## Implementation Plan

1. **Workspace `spec_root`/`target_dir` Split & Brace-Aware Routing (`CMP-CLI-APP`)**:
   * Update `CliWorkspace`, `resolve_cli_workspace`, `resolve_cli_eidos_dir`, and `resolve_hint_eidos_dirs` in `src/eidos/cli/_workspace.py` (`< 1,200` LOC) and `normalize_cli_repo_paths` in `src/eidos/cli/_shared.py` (`< 800` LOC).
   * Thread `ws.spec_root`, `ws.target_dir`, and `ws.repo_root` in `src/eidos/cli/{config_commands,doctor_commands,context_command,index_commands,delta_commands,spec_commands}.py` `(body-only; no spec mutation)`.
2. **Containment vs. Glob/Symlink Separation (`CMP-PROJECT-RESOLVER`, `CMP-TIERED-CONTEXT-COMPRESSOR`)**:
   * Update `normalize_repo_rel_path` in `src/eidos/core/workspace/project_paths.py` (exact identity on `project.py`) with `preserve_contained_symlinks` (relative + absolute) and wildcard/char-class/brace-only `<glob>/..` refusal (preserving literal `[id]`/`[...slug]`), and enforce 4-stage ordering in `src/eidos/core/index/context/{resolve,globs}.py`.
3. **AsciiDoc Block Stripper, Contract Parity & Lifecycle Root/Symlink Fixes (`CMP-SPEC-PARSER`, body-only callers)**:
   * Add `strip_asciidoc_fenced_blocks` in `src/eidos/core/spec/parser.py`; delegate `strip_fenced_code_blocks` in `src/eidos/core/spec/contracts/schema.py` `(body-only; no spec mutation)`; fix Click nested `add_command` (keeping private helper in `cli_lazy.py`/`cli.py` so `cli_python.py < 1,200` LOC), `--flag=value`, JSON-RPC `match`/`switch`, Rust `#[cfg(test)]`, reverse table-row phantoms, and T-SQL `CREATE OR ALTER` across `src/eidos/core/spec/contracts/{cli,cli_lazy,cli_python,parity,schema,source_rpc,source_parity,source_cli,dsl_parsers}.py` `(body-only; no spec mutation)`.
   * Fix `AuditEngine.__init__`, `ChangelogGenerator.__init__`, and `create_spec` in `src/eidos/core/lifecycle/{audit,changelog,scaffolder}.py` `(body-only; no spec mutation)`.
4. **Specs, Tests & Verification (`CMP-CLI-APP`, `CMP-PROJECT-RESOLVER`, `CMP-TIERED-CONTEXT-COMPRESSOR`, `CMP-SPEC-PARSER`, `CAP-LIVING-SPEC-ENGINE`)**:
   * Add `tests/test_cli_workspace_spec_root_guardrail.py::test_inv_cli_workspace_spec_root_and_containment`, update `eidos/architecture/components/{cli-app,project-resolver,tiered-context-compressor,spec-parser}.adoc` and `eidos/domains/spec-engine/capabilities/living-spec-engine.adoc` (`1.35.0`), then run `uv run pytest --cov=src/eidos`, `uv run ruff check src/ tests/`, `uv run ty check src/`, `uv run eidos delta verify DLT-2026-227-SPLIT-CLIWORKSPACE-SPEC-ROOT-953D --json`, `uv run eidos delta apply DLT-2026-227-SPLIT-CLIWORKSPACE-SPEC-ROOT-953D`, and `uv run eidos drift --uncommitted --json`.
