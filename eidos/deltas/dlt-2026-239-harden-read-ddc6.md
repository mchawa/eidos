---
type: delta/mutation
id: DLT-2026-239-HARDEN-READ-DDC6
title: "Harden Read-Only Context Retrieval, Storage Recovery, Workspace Containment, and Docs Parity"
status: applied
intent:
  kind: enabler
  motivation: "Remediate Wave 3 Domains 2 and 4 findings (X1-X5, W1-W8): separate explicit persist_cache/allow_refresh read-only flags from db_path/eidos_dir, expand CAP-*-owned direct invariants at anchor tier, wait-and-retry concurrent SQLite corruption recovery, thread source_file_path into hotspots.py ref resolution, harden post-collapse drive prefixes, broken/looping eidos/ and repo_root symlinks, symlink-loop-safe gitignore/exclude/CLAUDE.md resolution, literal route-bracket glob matching, dir_fd chmod permission recovery, portable devcontainer mounts, and docs examples."
mutations:
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
    details: "Bind INV-CONTEXT-READONLY-AND-WORKSPACE-CONTAINMENT, add explicit persist_cache/allow_refresh flags with is_conn_read_only gating, preserve eidos_dir for read-only semantic encoding, and expand CAP-*-owned direct invariants to implementing components."
    expect:
      body:
        contains:
          - "INV-CONTEXT-READONLY-AND-WORKSPACE-CONTAINMENT"
          - "persist_cache"
          - "expand_cap_to_components"
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
    details: "Add explicit allow_refresh: bool = True to execute_fts_query so read-only queries skip inline refresh without disabling encode_semantic_query."
    expect:
      body:
        contains:
          - "allow_refresh: bool = True"
          - "encode_semantic_query"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Wait on blocking advisory lock and retry attempt == 1 when concurrent SQLite corruption recovery encounters a held lock."
    expect:
      body:
        contains:
          - "concurrent corruption recovery"
          - "blocking advisory lock"
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    details: "Select file_path and thread source_file_path into resolve_ref across hotspots.py ratchet_baseline and shadow boundary checks."
    expect:
      body:
        contains:
          - "source_file_path"
          - "ratchet_baseline"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Reject post-collapse drive prefixes in normalize_repo_rel_path, fail closed on broken/looping eidos/ and symlinked repo_root, guard gitignore/exclude against symlink loops, escape literal route brackets in match_path_pattern, and use dir_fd chmod in safe_rmtree."
    expect:
      body:
        contains:
          - "re-check Windows drive prefixes"
          - "directly symlinked or looping"
          - "dir_fd"
  - operation: modify
    target: CMP-AGENT-ONBOARDING
    details: "Resolve symlinked CLAUDE.md safely via _safe_resolve_or_none in project_claude_import_block."
    expect:
      body:
        contains:
          - "_safe_resolve_or_none"
          - "symlink loops never crash"
vcs:
  branch: feat/dlt-2026-239-context-storage-and-workspace-hardening
  base_commit: 922ab7286dd95340c04e4ffa18ec7e27f38686c8
---
# SpecDelta: Harden Read-Only Context Retrieval, Storage Recovery, Workspace Containment, and Docs Parity

## Problem Statement
Wave 3 deep audit across Context/Storage (Domain 2: X1–X5) and Workspace/Safe-FS/DevContainer/Docs (Domain 4: W1–W8) surfaced 13 verified bugs rooted in overloaded `None` read-only toggles (`db_path=None`/`eidos_dir=None`), missing CAP-invariant component expansion, non-waiting concurrent corruption recovery, missing `source_file_path` in `hotspots.py`, inconsistent containment/symlink-loop handling across workspace modules, literal route-bracket glob misclassifications, path-based `os.chmod` in `safe_rmtree`, fragile host `~/.gemini` bind mounts, and stale docs examples.

## Proposed Specification Changes
Co-evolve `CMP-TIERED-CONTEXT-COMPRESSOR`, `CMP-FTS-QUERY-ENGINE`, `CMP-GRAPH-STORAGE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-PROJECT-RESOLVER`, and `CMP-AGENT-ONBOARDING`, and bind `INV-CONTEXT-READONLY-AND-WORKSPACE-CONTAINMENT` to `tests/test_context_storage_and_workspace_hardening.py::test_inv_context_readonly_and_workspace_containment`.

## Implementation Plan
1. Decouple `persist_cache`/`allow_refresh` read-only flags in `fts_query.py`, `memories.py`, `resolve.py`, `rank.py`, and `eval_harness.py` (X1–X2), expand `CAP-*`-owned direct invariants (X3), add blocking-lock wait-and-retry on corruption recovery in `storage.py` (X4), and thread `source_file_path` in `hotspots.py` (X5).
2. Harden `project_paths.py`, `workspace_context.py`, `project_git.py`, `agents_md.py`, `project_globs.py`, `safe_fs.py`, `.devcontainer/devcontainer.json`, and `docs/concepts/{architectural-index,design}.md` (W1–W8).
3. Verify via `ruff`, `ty`, targeted + regression `pytest` (`test_safe_fs_guardrail.py`, `test_context.py`, `test_workspace_context_invariants.py`, `test_docs_sync.py`), `eidos delta verify/apply`, `eidos validate --fail-on-warnings`, `eidos drift`, and fresh-context adversarial diff review.
