---
type: agent/memory
id: MEM-PASS-NO-SHOW-SIGNATURE-TO-MACHINE-135C
title: Pass --no-show-signature to machine-parsed git log calls
category: feedback
status: active
summary: "Always pass --no-show-signature on git log commands whose stdout is parsed line-by-line (such as --format=%H %P in memories.py, cochange.py, and delta_baseline.py)."
targets:
  entities:
    - CMP-TIERED-CONTEXT-COMPRESSOR
  paths:
    - src/eidos/core/index/context/memories.py
verified_at: "2026-12-25"
verified_commit: 032b322d300737fb9b123b4dc705796b8c4f6756
---
# Memory: Pass --no-show-signature to machine-parsed git log calls

## Guidance

Always pass --no-show-signature on git log commands whose stdout is parsed line-by-line (such as --format=%H %P in memories.py, cochange.py, and delta_baseline.py). When log.showSignature=true is set globally, Git prints gpg signature lines to stdout before each GitHub-signed squash-merge commit hash, breaking line-0 OID parsing.

## Why

GitHub GPG-signs squash-merge commits; without --no-show-signature, lines[0].split()[0] parses 'gpg:' instead of the commit OID.
