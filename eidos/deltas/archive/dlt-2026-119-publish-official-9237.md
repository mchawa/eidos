---
type: delta/mutation
id: DLT-2026-119-PUBLISH-OFFICIAL-9237
title: Publish Official Eidos Node.js CLI Launcher Package to npm
status: rejected
intent:
  kind: feature
  motivation: "Provide an official, zero-dependency Node.js CLI package (eidos-ai on npm) so JavaScript/TypeScript developers and polyglot teams can execute Eidos directly via 'npx eidos-ai' or 'npm install -g eidos-ai' with ~200ms warm startup latency (direct cached venv execution) and automatic uv/Python provisioning."
vcs:
  branch: main
  base_commit: 0bc0f43c83c19d5afb79a347a98f24309e78d4b2
mutations:
  - operation: modify
    target: ARCH-EIDOS
  - operation: modify
    target: SYS-EIDOS
  - operation: modify
    target: CMP-DOCS-GETTING-STARTED
  - operation: modify
    target: CNT-EIDOS-DOCS
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-NPM-CLI-CONFORMANCE
---
# SpecDelta: Publish Official Eidos Node.js CLI Launcher Package to npm
