---
type: delta/mutation
id: DLT-2026-217-DECOMPOSE-BACKEND-ORCHESTRATORS-AND-DRIFT-9E4B
title: Decompose Giant Backend Orchestrators into Typed Pipeline Stages and DriftEvalContext
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the 4 largest monolithic single-function backend orchestrators (build_tiered_context_slice at 1,476 LOC, detect_drift at 1,242 LOC, _extract_python_cli_model at 1,071 LOC, and _apply_sync_write_transaction at 899 LOC) and unify dual working-tree vs. --head snapshot evaluation in CMP-DRIFT-DETECTOR behind an immutable DriftEvalContext, enforcing < 1,200 LOC per module, acyclic DAGs, and 100% facade re-export identity across all four components."
vcs:
  branch: main
  base_commit: 97a6512e078b7083fa21d1889fa94d20c300ac8f
mutations:
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES
---
# SpecDelta: Decompose Giant Backend Orchestrators into Typed Pipeline Stages and DriftEvalContext
