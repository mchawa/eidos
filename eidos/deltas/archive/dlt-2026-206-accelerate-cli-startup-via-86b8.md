---
type: delta/mutation
id: DLT-2026-206-ACCELERATE-CLI-STARTUP-VIA-86B8
title: Accelerate CLI Startup via Lazy Subcommand Dispatch and Deferred Version Resolution
status: applied
intent:
  kind: enabler
  motivation: "Eliminate ~160-240 ms of eager import and subprocess startup overhead on every eidos CLI invocation (where eidos --version takes ~239 ms and SQLite-backed find-symbol/context queries spend ~95% of wall time importing unselected command modules and spawning git describe at package import time) without introducing a persistent background daemon (preserving EXP-2026-007's 0 MB idle RSS and POL-ZERO-AI-CALL-DEPENDENCY)."
vcs:
  branch: main
  base_commit: 427b5a958cd38b8c3592c331e1e88130810cbeb5
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: add
    target: INV-CLI-LAZY-SUBCOMMAND-STARTUP
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
---
# SpecDelta: Accelerate CLI Startup via Lazy Subcommand Dispatch and Deferred Version Resolution
