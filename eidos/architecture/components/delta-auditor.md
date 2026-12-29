---
type: tech/component
id: CMP-DELTA-AUDITOR
title: DeltaAuditor
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/lifecycle/audit.py
---
# Component: DeltaAuditor

## Responsibility
Audits the reverse-dependency blast radius and residual token leaks for entities removed or deprecated by SpecDeltas (`operation: remove | deprecate`), classifying findings into active spec leaks, active code leaks, and historical archive references using the indexed `file_tokens_fts` table.

## Key Responsibilities & Collaborators
- **Index-Driven Tombstone & Token Scanning (`DEC-AUDIT-INDEX-SCOPED-DISCOVERY`)**: Resolves SpecDelta targets via `_resolve_delta_lookup` (returning structured `ERROR` results rather than uncaught `ValueError` exceptions when an abbreviated `DLT-*` prefix matches multiple SpecDeltas), validates that `mutations` is a list of dicts fail-closed (`status='ERROR'`, `is_clean=False` rather than raising `TypeError` or failing open as `NO_DELETIONS` on null/scalar/string entries), and queries `file_tokens_fts` and `indexed_files` in `CMP-GRAPH-STORAGE` (`index.db`) to locate governed specification, source, and test files referencing removed/deprecated targets or `tombstone.search_tokens` in sub-millisecond time.
- **Leak Classification, Tombstone `allowed_reasons` & Graph Integrity (`INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY`)**: Evaluates `tombstone.allowed_reasons` (`path` prefix/exact matches normalized via `normalize_rel_path` and optional `pattern` substring/regex filters) and polyglot inline exemption annotations (`#`, `//`, `/*`, `--`, `<!--` prefixes for `eidos:tombstone` and `eidos:allow-retired`) alongside acknowledged historical references (`applied`/`rejected` SpecDeltas and `adopted`/`discarded` Explorations) and semantic negative-test predicates (without hardcoded filename exemptions such as `test_audit.py`) to distinguish blocking `active_spec_leak` and `active_code_leak` findings, and verifies zero dangling graph edges.

## Public Surface
- `AuditEngine(repo_root: Path | None = None, eidos_dir: Path | None = None)`
- `AuditEngine.audit_delta(delta_id_or_path: str) -> DeltaAuditResult`
- `DeltaAuditResult`, `DeltaAuditResult.to_dict() -> dict[str, Any]`, `DeltaAuditResult.to_json() -> str`

## Design Constraints & Operational Notes
- **Strictly Governed Boundary (`POL-GIT-SOURCE-OF-TRUTH`)**: Scans only files governed by `eidos/` specifications (`indexed_files` in `index.db`), avoiding Git subprocesses and unowned repository directories.
