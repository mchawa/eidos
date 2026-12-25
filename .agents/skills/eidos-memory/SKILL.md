---
name: eidos-memory
description: "Git-native team operational memory (eidos/memory/mem-*.md via eidos memory). Load when corrected or after hitting a non-obvious build/test/CI/tooling gotcha, reconciling stale/expired memories surfaced in eidos context or eidos drift, or auditing/promoting team notes into formal DEC-*/INV-*/POL-* specs."
license: MIT
metadata:
  author: mchawa
  version: "6.0.1"
  min_cli_version: "1.0.0"
---
# Eidos Team Auto-Memory (`eidos-memory`)

`eidos/memory/` stores **shared, Git-tracked team operational memory** (`type: agent/memory`, one `mem-*.md` per entry) across all coding agents (in monorepos, pass `-p <subproject>/eidos` or rely on `--file`/`--from-diff` auto-routing). Personal preferences never belong here.

## 1. When & How to Save (Capture Immediately, Disclose Explicitly)

Capture **immediately** when triggered—before switching contexts or waiting for diff review—and include an explicit `Memory:` line (`added/updated MEM-*` or `none needed`) in your final reply (read-only reviewers may emit a `Suggested Memory` note for the author/builder to persist):
* User corrects a repo assumption/convention, **or** you recover from a non-obvious build/test/runtime/CI/UI/tooling trap or bug root cause (`--category feedback`, no TTL).
* Time-bounded operational constraint, freeze, CI cap, or migration caveat (`--category project --expires YYYY-MM-DD`).
* Shared operational dashboard, staging URL, or benchmark (`--category reference`).

**Search first** (`eidos memory search "<query>" --json`) and update in place if an entry exists. `--summary` is optional (auto-derived). Prefer narrow `--file "<path|glob>"` or `--entity` anchors on multi-file PRs (auto-infers owning `CMP-*`/`CNT-*`; `--no-auto-entities` opts out) and reserve `--from-diff` for focused 1–3 file fixes:

```bash
eidos memory search "pnpm web" --json
eidos memory add --title "Use pnpm in web frontend" --category feedback \
  --guidance "Use pnpm exec vitest and pnpm build inside apps/web; npm fails on devEngines." \
  --why "package.json devEngines pins pnpm." --file "apps/web/**" --json

# Focused 1-3 file diff anchoring (excludes eidos/memory/**)
eidos memory add --title "Keep integration DB fixtures real" --guidance "Pass tmp_path SQLite DBs." --from-diff --json
eidos memory update MEM-USE-PNPM-A1B2 --guidance "Updated command..." --json
```

## 2. What NEVER to Save

* Personal style, tone, verbosity, or local IDE preferences (`category: user` rejected).
* Facts derivable from source code, Git log, or existing `eidos/` specs.
* Architectural boundaries, contracts, or permanent rules—record as `DEC-*`, `INV-*`, or `POL-*`.
* One-off debugging notes for a localized typo.

## 3. Freshness, Audit & Promotion

* `eidos context` attaches relevant active memories with `freshness` (`fresh`, `stale`, `expired`, `unverifiable`) and compact `guidance` on `guardrails`/`deep`; unreachable `verified_commit` SHAs resolve automatically across squash-merges/rebases (shallow-clone boundaries stay `unverifiable`).
* `eidos drift` surfaces `affected_memories` and `eidos doctor` reports `checks.team_memories` (both non-blocking).
* Before trusting a `stale`, `expired`, or `unverifiable` note, verify against live code, then run `eidos memory verify <ID>`, `eidos memory update <ID>`, or `eidos memory archive <ID>`.
* After refactors renaming anchored paths/commands, update or archive affected notes; inspect via `eidos memory list --json`, `eidos memory show <ID> --json`, and `eidos memory audit --json` (always exit `0`).
* Promote/archive notes once enforced by `DEC-*`/`INV-*`/`POL-*` so `eidos context` caps stay focused: `eidos memory promote <ID> --to <decision|invariant|policy> --spec-id <SPEC-ID>`.
