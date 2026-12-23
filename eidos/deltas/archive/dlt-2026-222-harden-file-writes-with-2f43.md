---
type: delta/mutation
id: DLT-2026-222-HARDEN-FILE-WRITES-WITH-2F43
title: "Harden File Writes with SafeFS Guardrail, Canonical Path Normalization, and Boundary Parser Fuzzing"
status: applied
intent:
  kind: enabler
  motivation: "Replace piecemeal per-file symlink write patches and ad-hoc path normalizers with structural guarantees across Eidos core and portal: (1) consolidate existing atomic_write_bytes and new safe_mkdir/safe_write_text/safe_write_bytes/safe_unlink primitives into src/eidos/core/workspace/safe_fs.py backed by an AST CI write guardrail across all workspace writers; (2) unify duplicated repo-relative path and symlink-escape normalization behind canonical normalize_repo_rel_path in project_paths.py; and (3) fuzz adversarial boundary parsers (containment graphs, globs, Mermaid sanitization/highlighting, and YAML flow sequences) with deterministic Hypothesis and fast-check property suites."
vcs:
  branch: main
  base_commit: 07f5d8bec3bea1ef985a6615eb77412cc386e1ad
mutations:
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-PORTAL-BUILDER
  - operation: modify
    target: CMP-REPO-INITIALIZER
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL
  - operation: add
    target: INV-BOUNDARY-PARSER-PROPERTY-FUZZING
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ
---
# SpecDelta: Harden File Writes with SafeFS Guardrail, Canonical Path Normalization, and Boundary Parser Fuzzing
