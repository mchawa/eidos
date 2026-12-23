---
type: delta/mutation
id: DLT-2026-164-ELIMINATE-TEST-ONNX-BOTTLENECK-5A3A
title: "Eliminate Test ONNX Bottleneck, Vite 8 Deprecation, and Spec Hygiene Warnings"
status: applied
intent:
  kind: enabler
  motivation: "Local test runs currently stall for ~8 minutes when Harrier ONNX is provisioned because test_cli_index_commands runs 'eidos index sync' without --no-semantic, Vite 8 emits a __dirname deprecation warning on every portal build, and dlt-2026-119-publish-official-9237.md emits 7 Asciidoctor list-item index warnings during Vitest."
vcs:
  branch: main
  base_commit: 7248a3e1fe77d5795ae1347f569450b7df663b7f
mutations:
  - operation: modify
    target: CNT-EIDOS-PORTAL
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-ASCIIDOC-ZERO-WARNING-HYGIENE
---
# SpecDelta: Eliminate Test ONNX Bottleneck, Vite 8 Deprecation, and Spec Hygiene Warnings
