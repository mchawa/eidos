---
type: agent/memory
id: MEM-AVOID-NESTED-FLAG-TOKENS-INSIDE-1C5E
title: Avoid nested flag tokens inside quoted bash examples in docs
category: feedback
status: active
summary: Keep quoted eidos arguments in docs/**/*.md bash fences free of nested --flag tokens because test_docs_sync.py splits lines on whitespace.
targets:
  entities:
    - CMP-DOCS-USER-GUIDES
  paths:
    - docs/guides/**
    - tests/test_docs_sync.py
verified_at: "2026-12-04"
verified_commit: 2465e2d8750547810c402114d1c4e86cbd7ac495
---
# Memory: Avoid nested flag tokens inside quoted bash examples in docs

## Guidance

In docs/**/*.md bash code blocks containing eidos invocations, avoid embedding unrelated --flag tokens inside quoted string arguments because test_documented_cli_flags_match_live_command_tree splits lines on whitespace and checks every --token against the eidos subcommand.

## Why

test_docs_sync.py uses whitespace tokenization rather than shell quote parsing when scanning bash fences, causing false invalid-flag failures when a quoted argument contains a double-dash flag.
