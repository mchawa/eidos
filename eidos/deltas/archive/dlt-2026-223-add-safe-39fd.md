---
type: delta/mutation
id: DLT-2026-223-ADD-SAFE-39FD
title: Add safe_rmtree Guardrail and Migrate Surface Validator Extraction to SgRoot
status: applied
intent:
  kind: enabler
  motivation: "Retire two remaining structural fragility surfaces after 978d73d and 2881207: (1) add a mandatory-root, symlink- and junction-safe safe_rmtree primitive in src/eidos/core/workspace/safe_fs.py (re-exported on project.py), replace all 4 remaining raw shutil.rmtree calls in src/eidos/plugin/installer.py without silently swallowing containment errors, and extend the AST write guardrail to ban raw shutil.rmtree; and (2) extract SgRoot-native polyglot inheritance and re-export AST extraction into src/eidos/core/spec/surface_ast.py, eliminating text-flattened regex parsing over base clauses, the comment/string-spoofable full-source extends regex fallback, and regex comment stripping in Rust visibility normalization."
vcs:
  branch: main
  base_commit: 765f3268c38ef07a445b966f6831ed6a77d609e7
mutations:
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL
  - operation: add
    target: INV-SURFACE-VALIDATOR-SGROOT-AST-EXTRACTION
---
# SpecDelta: Add safe_rmtree Guardrail and Migrate Surface Validator Extraction to SgRoot
