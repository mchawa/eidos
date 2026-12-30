---
type: delta/mutation
id: DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761
title: Simplify Proportional Security Controls and Decompose GraphStorage
status: applied
intent:
  kind: enabler
  motivation: "Execute the proportional security simplification authorized by DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE (DLT-2026-248) across Portal, Workspace/SafeFS, and GraphStorage—retiring custom dual-language Mermaid/YAML/CSS WAFs, same-user dir_fd/inode TOCTOU choreography, SQLite sidecar symlink checks, and $PWD/outermost-.git ambient-stop heuristics while preserving all in-scope trust boundaries—and decompose the 1,822-LOC GraphStorage monolith (storage.py) into five strictly acyclic < 800 LOC modules with storage_conn.py as the sole sqlite3.connect(...) chokepoint."
tombstone:
  search_tokens:
    - "mermaid_sanitize.py"
    - "mermaid_click_vectors.json"
    - "_SUPPORTS_SAFE_FD"
    - "_open_contained_dir_fd"
    - "_remove_contained_tree"
    - "_find_lexical_symlink_escape"
    - "_find_tainted_pwd_symlink_for_path"
    - "_find_symlink_below_git_root"
    - "_ambient_stop_ancestors"
    - "_infer_ambient_mount_repo_root"
    - "isUnsafeMermaidClickStatement"
    - "sanitizeMermaidCode"
    - "DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT"
mutations:
  - operation: modify
    target: SYS-EIDOS
    details: "Update the proportional hardening note in eidos/system.md to record completion of legacy WAF and workspace TOCTOU/$PWD simplification under DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761."
    expect:
      body:
        contains:
          - "Proportional Hardening Status"
          - "DLT-2026-250-SIMPLIFY-PROPORTIONAL-5761"
  - operation: modify
    target: CTR-EIDOS-PORTAL
    details: "Bump CTR-EIDOS-PORTAL to 1.4.2 and replace Option A Mermaid/CSS tokenizer WAF wording with proportional upstream Mermaid securityLevel 'strict', locked secure keys, and hardened dompurifyConfig."
    expect:
      frontmatter:
        version: "1.4.2"
      body:
        contains:
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
          - "dompurifyConfig"
  - operation: modify
    target: CNT-EIDOS-PORTAL
    details: "Remove retired sanitizeMermaidCode reference from DEC-PORTAL-DOCUMENT-MERMAID-RENDERING in CNT-EIDOS-PORTAL."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PORTAL-DOCUMENT-MERMAID-RENDERING"
      body:
        contains:
          - "renderMermaidSvg"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Simplify mermaid.ts to proportional upstream Mermaid securityLevel 'strict', locked secure keys, and declarative dompurifyConfig; drop sanitizeMermaidCode calls in frontend views and rebuild assets/portal/bundle.html.gz."
    expect:
      body:
        contains:
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
          - "dompurifyConfig"
          - "MERMAID_FORBIDDEN_DOMPURIFY_TAGS"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Delete src/eidos/portal/mermaid_sanitize.py, inline _sanitize_mermaid_node_id into src/eidos/portal/mermaid.py, remove unused re-export in generator.py, and drop mermaid_sanitize.py from source_path."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/portal/generator.py"
          - "src/eidos/portal/explorations.py"
          - "src/eidos/portal/design_payload.py"
          - "src/eidos/portal/mermaid.py"
      body:
        contains:
          - "_sanitize_mermaid_node_id"
          - "DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE"
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
    details: "Remove retired portal/mermaid_sanitize.py sharing and ambient-stop wording from CMP-MERMAID-VALIDATOR while keeping src/eidos/core/spec/mermaid_syntax.py intact."
    expect:
      body:
        contains:
          - "Pure-Stdlib Mermaid Syntax Primitives"
          - "mermaid_validator.py"
  - operation: modify
    target: INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY
    details: "Update INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY to reflect repo-root containment in create_spec and self-contained mermaid_syntax.py ownership."
    expect:
      frontmatter:
        rule: "centralize pure-stdlib Mermaid syntax primitives in src/eidos/core/spec/mermaid_syntax.py"
        test_binding: "tests/test_catalog_scaffolder_validator_hardening.py::test_inv_catalog_scaffolder_and_mermaid_validator_parity"
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
    details: "Simplify portal invariants and prose in CAP-LIVING-WEB-PORTAL to drop retired custom Mermaid click/link WAF clauses while preserving all in-scope portal XSS, selection, and server-isolation guarantees."
    expect:
      body:
        contains:
          - "dompurifyConfig"
          - "INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY"
  - operation: modify
    target: INV-PORTAL-AND-CLI-RESILIENCE-HARDENING
    details: "Drop retired semicolon-chained click-directive WAF clause from INV-PORTAL-AND-CLI-RESILIENCE-HARDENING."
    expect:
      frontmatter:
        rule: "tolerate null/malformed frontmatter dicts and sanitize custom C4 tier IDs/titles"
        test_binding: "tests/test_bug_hunt_wave4_cli_portal.py::test_inv_portal_and_cli_resilience_hardening"
  - operation: modify
    target: INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY
    details: "Replace retired click-WAF parity clause with Mermaid securityLevel 'strict', locked secure keys, and hardened dompurifyConfig guardrail alongside useSelectedEntity live selection."
    expect:
      frontmatter:
        rule: "hardened dompurifyConfig"
        test_binding: "tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity"
  - operation: modify
    target: INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING
    details: "Drop retired mermaid_sanitize.py/link-corpus WAF clauses from INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING while keeping chunk filename, IPv6/Host isolation, _sanitize_mermaid_node_id parity, verbatim trimmed copy, and markdown.ts/SpecReader hardening."
    expect:
      frontmatter:
        rule: "PortalGenerator (portal/mermaid.py) must sanitize C4 Level 1-3 node IDs"
        test_binding: "tests/test_portal_sync_and_isolation_hardening.py::test_inv_portal_sync_isolation_and_mermaid_hardening"
  - operation: modify
    target: CLT-WEB-PORTAL
    details: "Replace custom SVG/sentinel WAF prose in CLT-WEB-PORTAL with proportional upstream Mermaid strict hygiene."
    expect:
      body:
        contains:
          - "Proportional Upstream Mermaid Strict Hygiene"
          - "dompurifyConfig"
  - operation: modify
    target: UIC-PORTAL-READER
    details: "Replace sanitizeMermaidCode and sanitized raw-source fallback wording in UIC-PORTAL-READER with upstream Mermaid strict/secure/dompurifyConfig and raw-source fallback."
    expect:
      body:
        contains:
          - "dompurifyConfig"
          - "raw-source fallback"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Retire DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT, INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT, and INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT; add DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT and update safe_fs.py and workspace_context.py prose."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT"
      body:
        contains:
          - "DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT"
          - "shutil.rmtree"
  - operation: remove
    target: INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT
    details: "Retire out-of-envelope $PWD/outermost-.git ambient-stop invariant under DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE and DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT."
  - operation: remove
    target: INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT
    details: "Retire out-of-envelope pre-dereference lexical-first symlink invariant under DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE and DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT."
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Update CMP-REPO-CONFIG prose to reflect simple repo-root/nearest-.git containment in config_validation.py under DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT."
    expect:
      body:
        contains:
          - "Simple Repo-Root Containment"
          - "DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT"
  - operation: modify
    target: CMP-CLI-APP
    details: "Update CMP-CLI-APP prose to remove retired lexical-first helper references and cite DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT."
    expect:
      body:
        contains:
          - "DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT"
          - "find_symlink_ancestor"
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
    details: "Update CMP-LIFECYCLE-SCAFFOLDER prose to replace ambient-stop git_stop wording with repo-root symlink containment."
    expect:
      body:
        contains:
          - "repo-root symlink containment"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Expand source_path to all 6 decomposed GraphStorage modules, add DEC-STORAGE-CHOKEPOINT-DECOMPOSITION, narrow INV-SQLITE-CONNECT-CHOKEPOINT to storage_conn.py, and bind INV-STORAGE-CHOKEPOINT-DECOMPOSITION."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/graph/storage.py"
          - "src/eidos/core/index/graph/storage_locks.py"
          - "src/eidos/core/index/graph/storage_schema.py"
          - "src/eidos/core/index/graph/storage_conn.py"
          - "src/eidos/core/index/graph/storage_caches.py"
          - "src/eidos/core/index/graph/graph_index.py"
        decisions.id:
          - "DEC-STORAGE-CHOKEPOINT-DECOMPOSITION"
        invariants.id:
          - "INV-SQLITE-CONNECT-CHOKEPOINT"
          - "INV-STORAGE-CHOKEPOINT-DECOMPOSITION"
      body:
        contains:
          - "DEC-STORAGE-CHOKEPOINT-DECOMPOSITION"
          - "INV-STORAGE-CHOKEPOINT-DECOMPOSITION"
          - "storage_conn.py"
  - operation: modify
    target: INV-SQLITE-CONNECT-CHOKEPOINT
    details: "Narrow INV-SQLITE-CONNECT-CHOKEPOINT to src/eidos/core/index/graph/storage_conn.py backed by ValidatedCacheDb simple repo-root containment and direct index.db/.cache/eidos/ symlink and loop rejection."
    expect:
      frontmatter:
        rule: "src/eidos/core/index/graph/storage_conn.py"
        test_binding: "tests/test_safe_fs_guardrail.py::test_inv_sqlite_connect_chokepoint_guardrail"
  - operation: add
    target: INV-STORAGE-CHOKEPOINT-DECOMPOSITION
    details: "Bind INV-STORAGE-CHOKEPOINT-DECOMPOSITION on CMP-GRAPH-STORAGE to tests/test_storage_decomposition.py::test_inv_storage_chokepoint_decomposition."
    expect:
      frontmatter:
        rule: "five strictly acyclic < 800 LOC modules under src/eidos/core/index/graph/"
        test_binding: "tests/test_storage_decomposition.py::test_inv_storage_chokepoint_decomposition"
  - operation: modify
    target: CNT-EIDOS-INDEX
    details: "Update CNT-EIDOS-INDEX Architectural Boundary to list all 5 graph/storage*.py modules and cite storage_conn.py as the INV-SQLITE-CONNECT-CHOKEPOINT module."
    expect:
      body:
        contains:
          - "graph/storage_conn.py"
          - "DEC-STORAGE-CHOKEPOINT-DECOMPOSITION"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Update INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL allowlist to 9 modules (storage_locks.py, storage_conn.py), simplify INV-BOUNDARY-PARSER-PROPERTY-FUZZING, and update GraphStorage module prose."
    expect:
      body:
        contains:
          - "storage_conn.py"
          - "INV-STORAGE-CHOKEPOINT-DECOMPOSITION"
  - operation: modify
    target: INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL
    details: "Update safe_fs AST allowlist from storage.py (8 modules) to storage_locks.py and storage_conn.py (9 modules), removing the write-free storage.py facade."
    expect:
      frontmatter:
        rule: "9-module cache/temp/build allowlist (graph_index.py, storage_locks.py, storage_conn.py"
        test_binding: "tests/test_safe_fs_guardrail.py::test_inv_safe_fs_atomic_write_guardrail"
  - operation: modify
    target: INV-BOUNDARY-PARSER-PROPERTY-FUZZING
    details: "Drop retired Python Mermaid WAF fuzzing clause from INV-BOUNDARY-PARSER-PROPERTY-FUZZING while retaining validate_contained_path lstat oracle and normalize_repo_rel_path/glob fuzzing."
    expect:
      frontmatter:
        rule: "validate_contained_path against an independent step-by-step lstat oracle"
        test_binding: "tests/test_boundary_property_fuzz.py::test_inv_boundary_parser_property_fuzzing"
vcs:
  branch: refactor/proportional-security-simplification
  base_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# SpecDelta: Simplify Proportional Security Controls and Decompose GraphStorage

## Problem Statement
`DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE` (`DLT-2026-248`) codified Eidos's real trust boundaries (fork-PR read-only CI safety, browser-to-localhost portal isolation, standard static-portal XSS hygiene, and Eidos's own supply chain) and explicitly excluded local concurrent same-user TOCTOU attackers, adversarial `$PWD` shell-state smuggling, and custom dual-language Mermaid/YAML/CSS parser WAFs. Three high-complexity subsystems still carried thousands of lines of out-of-envelope controls and a remaining `1,822`-LOC monolith:

1. **Portal Mermaid/CSS WAFs (`CMP-PORTAL-ASSETS`, `CMP-PORTAL-GENERATOR`)**: `src/eidos/portal/frontend/src/lib/mermaid.ts` (`2,214` LOC) and `src/eidos/portal/mermaid_sanitize.py` (`395` LOC) re-implemented custom CSS lexers, YAML shape scanners, entity-sentinel decoders, and click-directive parsers on top of Mermaid `securityLevel: "strict"` and `DOMPurify`.
2. **Workspace & SafeFS Containment (`CMP-PROJECT-RESOLVER`, `CMP-REPO-CONFIG`, `CMP-CLI-APP`, `CMP-LIFECYCLE-SCAFFOLDER`)**: `safe_fs.py`, `workspace_context.py`, and `config_validation.py` maintained manual `dir_fd`/`O_NOFOLLOW`/`samestat`/`st_dev` recursive tree walkers, `$PWD` smuggling heuristics, outermost-`.git` ambient-stop tables, and pre-dereference lexical helpers.
3. **GraphStorage Monolith (`CMP-GRAPH-STORAGE`)**: `src/eidos/core/index/graph/storage.py` (`1,822` LOC) coupled SQLite sidecar TOCTOU checks, `$PWD`/`tainted_git` workspace imports, advisory locks, 19-table DDL, connection opening, opportunistic caches, and provenance primitives in one file.

## Proposed Specification Changes
- **Portal Simplification (`CTR-EIDOS-PORTAL` `1.4.2`, `CNT-EIDOS-PORTAL`, `CMP-PORTAL-ASSETS`, `CMP-PORTAL-GENERATOR`, `CMP-MERMAID-VALIDATOR`, `CAP-LIVING-WEB-PORTAL`, `CLT-WEB-PORTAL`, `UIC-PORTAL-READER`)**: Rely on upstream Mermaid `securityLevel: "strict"`, locked `secure` keys, and declarative `dompurifyConfig` in `mermaid.ts`; delete `src/eidos/portal/mermaid_sanitize.py` and `tests/fixtures/mermaid_click_vectors.json`; inline `_sanitize_mermaid_node_id` into `src/eidos/portal/mermaid.py`; rebuild `assets/portal/bundle.html.gz`; simplify affected portal invariants in place without weakening in-scope XSS, Host/Origin/CORP isolation, or live-selection guarantees.
- **Workspace & SafeFS Simplification (`CMP-PROJECT-RESOLVER`, `CMP-REPO-CONFIG`, `CMP-CLI-APP`, `CMP-LIFECYCLE-SCAFFOLDER`, `SYS-EIDOS`)**: Retire `DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT`, `INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT`, and `INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT`; record `DEC-WORKSPACE-SIMPLE-REPO-ROOT-CONTAINMENT`; back `safe_rmtree` with validated containment + stdlib `shutil.rmtree` + contained writable retry; simplify `validate_contained_path`, `resolve_workspace_context`, and `_find_symlink_parent_for_config` to walk strictly below `repo_root` / `Path.cwd()` / nearest `.git` while naturally tolerating benign host mounts.
- **GraphStorage 5-Module Acyclic Decomposition (`CMP-GRAPH-STORAGE`, `CNT-EIDOS-INDEX`, `CAP-LIVING-SPEC-ENGINE`)**: Split `storage.py` into five `< 800` LOC modules (`storage_locks.py -> storage_schema.py -> storage_conn.py -> storage_caches.py -> storage.py`) with `DEC-STORAGE-CHOKEPOINT-DECOMPOSITION` and `INV-STORAGE-CHOKEPOINT-DECOMPOSITION`; narrow `INV-SQLITE-CONNECT-CHOKEPOINT` to `storage_conn.py`; update `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL` allowlist from `storage.py` to `storage_locks.py` and `storage_conn.py` (9-module allowlist); simplify `validate_cache_db` and `_advisory_db_lock` to simple repo-root containment plus direct `index.db`/`.cache`/`eidos/` symlink/loop rejection.
- **Team Memory Reconciliation**: Archive obsolete `dir_fd` memories (`MEM-CHECK-OS-STAT-ALONGSIDE-OS-LSTAT-IN-2277`, `MEM-HANDLE-ENOTDIR-ALONGSIDE-ELOOP-FOR-O-C9D9`) and update `MEM-USE-MERMAID-V12-NUMERIC-ENTITIES-IN-EFF5`, `MEM-BUMP-TEST-BINDING-CACHE-VERSION-WHEN-D0EE`, `MEM-GUARD-WINDOWS-LOCKS-PIDS-UV-6B77`, `MEM-QUERY-SYMBOL-REFERENCES-WITH-COLLATE-D2F8`, and `MEM-ABSOLUTIZE-RELATIVE-PATHS-BEFORE-OS-6641`.

## Non-Goals
- Do not weaken any in-scope trust boundary from `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE`: Git `--end-of-options`/leading-`-` ref safety, `safe_load_yaml`, ReDoS-safe glob matching, simple repo-root symlink/NTFS-junction containment, `eidos portal serve` `Host`/`Origin`/`Sec-Fetch-Site`/CORP/framing isolation, `markdown-it` `html: false` + `DOMPurify`, or Mermaid `securityLevel: "strict"` + `secure` + `dompurifyConfig`.
- No HTTP endpoint, header, or `portal-data.v1.schema.yaml` wire-format changes (`CTR-EIDOS-PORTAL` patch bump `1.4.1 -> 1.4.2`).
- No CLI command/flag or `CTR-EIDOS-CLI` changes (`CNT-EIDOS-CLI` and `CTR-EIDOS-CLI` unchanged; covered via `CMP-CLI-APP`).

## Implementation Plan
1. **Portal Mermaid/CSS WAF Simplification (`CMP-PORTAL-ASSETS`, `CMP-PORTAL-GENERATOR`, `CMP-MERMAID-VALIDATOR`, `CTR-EIDOS-PORTAL`, `CNT-EIDOS-PORTAL`, `CAP-LIVING-WEB-PORTAL`, `CLT-WEB-PORTAL`, `UIC-PORTAL-READER`)**:
   - Simplify `src/eidos/portal/frontend/src/lib/mermaid.ts` (`2,214 -> 225` LOC), drop `sanitizeMermaidCode` calls in `ArchitectureView.tsx`, `DocumentMermaidBlock.tsx`, and `MermaidDiagram.tsx`, and rebuild `assets/portal/bundle.html.gz` (`<= 5 MiB` air-gapped limit).
   - Delete `src/eidos/portal/mermaid_sanitize.py` and `tests/fixtures/mermaid_click_vectors.json`, inline `_sanitize_mermaid_node_id` into `src/eidos/portal/mermaid.py`, drop unused re-export in `src/eidos/portal/generator.py`, update `src/eidos/core/spec/mermaid_syntax.py` docstring, and update Vitest/pytest suites and `tests/ci_plan.py`.
2. **Workspace & SafeFS Containment Simplification (`CMP-PROJECT-RESOLVER`, `CMP-REPO-CONFIG`, `CMP-CLI-APP`, `CMP-LIFECYCLE-SCAFFOLDER`, `SYS-EIDOS`)**:
   - Simplify `src/eidos/core/workspace/safe_fs.py`, `workspace_context.py`, `config_validation.py`, `config.py`, `project_paths.py`, `project.py`, `src/eidos/cli/_workspace.py`, and `src/eidos/core/lifecycle/scaffolder.py`; remove inline `$PWD`/ambient-stop loops in `src/eidos/core/lifecycle/archiver.py` (`CMP-DELTA-ENGINE`: body-only; no spec mutation) and `src/eidos/core/spec/references.py` (`CMP-SPEC-VALIDATOR`: body-only; no spec mutation).
   - Trim retired `$PWD`, `dir_fd` TOCTOU, and lexical-only tests across `tests/test_safe_fs_guardrail.py`, `tests/test_bug_hunt_wave_a_security.py`, `tests/test_phase1_containment_chokepoints.py`, `tests/test_wave2_sec_containment.py`, `tests/test_context_storage_and_workspace_hardening.py`, and `tests/test_cli_workspace_spec_root_guardrail.py` while keeping all in-scope containment and Hypothesis oracle tests intact.
3. **GraphStorage 5-Module Decomposition & Containment Simplification (`CMP-GRAPH-STORAGE`, `CNT-EIDOS-INDEX`, `CAP-LIVING-SPEC-ENGINE`)**:
   - Split `src/eidos/core/index/graph/storage.py` into `storage_locks.py`, `storage_schema.py`, `storage_conn.py`, `storage_caches.py`, and `storage.py` (all `< 800` LOC, linear acyclic DAG, `_resolve_storage_facade` monkeypatch parity), simplify `validate_cache_db` and `_advisory_db_lock`, update `src/eidos/core/index/graph/graph_index.py`, add `tests/test_storage_decomposition.py::test_inv_storage_chokepoint_decomposition`, and narrow `SQLITE_CONNECT_ALLOWLIST` / update `SAFE_FS_ALLOWLIST` in `tests/test_safe_fs_guardrail.py`.
4. **Co-Evolve Living Specs, Memories & Run Full CI Verification Gate**:
   - Co-evolve all listed living specs and archive/update affected `MEM-*` memories.
   - Verify `eidos delta verify DLT-2026-250 --json`, `eidos delta audit DLT-2026-250 --strict --json`, `eidos validate eidos --fail-on-warnings --json`, `eidos drift --uncommitted --json`, `ruff`, `ty check src/`, frontend `tsc`/`vitest`/`build_assets.py --check`, and full `pytest --cov` enforcing `POL-STATEMENT-TEST-COVERAGE` (`> 90.0%` per-file statement coverage across every module and `>= 90.0%` diff-line coverage) prior to fresh independent review and `eidos delta apply`.
