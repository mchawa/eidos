---
type: agent/memory
id: MEM-ADD-FUTURE-ANNOTATIONS-WITH-TYPE-F81A
title: Add future annotations with TYPE_CHECKING and strip ANSI in CI CLI tests
category: feedback
status: active
summary: "Always add 'from __future__ import annotations' to any Python module using 'if TYPE_CHECKING:' for type annotations (or quote forward refs), even if tests pass on Python 3.14+."
targets:
  entities:
    - CMP-CLI-APP
  paths:
    - src/eidos/cli/_shared.py
    - tests/test_cli_lazy_startup.py
verified_at: "2026-12-06"
verified_commit: 15c5015af9c594643588964ec1fa9f3e6755e4ec
---
# Memory: Add future annotations with TYPE_CHECKING and strip ANSI in CI CLI tests

## Guidance

Always add 'from __future__ import annotations' to any Python module using 'if TYPE_CHECKING:' for type annotations (or quote forward refs), even if tests pass on Python 3.14+. In CliRunner tests matching Rich panel/help text via regex, strip ANSI escape sequences first because GitHub Actions sets GITHUB_ACTIONS=true and TERM=xterm-256color.

## Why

Python 3.14+ enables PEP 649 deferred annotation evaluation by default, hiding NameError crashes on Python 3.11-3.13 when TYPE_CHECKING imports appear unquoted in annotations. Likewise, Rich emits ANSI escape sequences around box borders and command names under GitHub Actions runners.
