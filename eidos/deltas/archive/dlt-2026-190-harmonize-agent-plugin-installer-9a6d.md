---
type: delta/mutation
id: DLT-2026-190-HARMONIZE-AGENT-PLUGIN-INSTALLER-9A6D
title: "Harmonize Agent Plugin Installer with npx skills, Promote 24 Native Clients, Drop Target all and Lifecycle Hooks"
status: applied
intent:
  kind: feature
  motivation: "Harmonize `eidos plugin install/update/uninstall` with the open `npx skills` (`vercel-labs/skills`) ecosystem by replacing `.eidos-manifest.json` with root `skills-lock.json`, promoting all 24 coding assistants to first-class native `PluginInstallTarget` entries (10 universal `.agents/skills` + 14 custom-dir symlinks including `.claude/skills`, `.aider/skills`, `.kilocode/skills`, `.windsurf/skills`, `.roo/skills`, `.goose/skills`, `.continue/skills`, `.kiro/skills`, `.junie/skills`, `.trae/skills`, `.augment/skills`, `.devin/skills`, `.openhands/skills`, `.qwen/skills`), removing target `all`, requiring `npx-skills`/`npx` (`add` + `remove`) for other external `skills.sh` slugs, and completely dropping the agent lifecycle hooks subsystem (`eidos hook`, `hooks.py`, `hook_adapters.py`, `hooks.json`, `--hooks/--no-hooks`, `--launcher`, `plugin.hooks.*`, `plugin.launcher`, `EIDOS_HOOKS_ENABLED`)."
vcs:
  branch: main
  base_commit: 2465e2d8750547810c402114d1c4e86cbd7ac495
mutations:
  - operation: remove
    target: CMP-HOOK-RUNNER
  - operation: remove
    target: CMP-HOOK-MANAGER
  - operation: remove
    target: INV-AGENT-DRIFT-HOOK
  - operation: remove
    target: INV-HOOK-CLI-NATIVE
  - operation: modify
    target: ARCH-EIDOS-001
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-PLUGIN-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CLI
  - operation: modify
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: remove
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: add
    target: CMP-CLI-DOCTOR-COMMANDS
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-REPO-CONFIG
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-PLUGIN-INSTALL-TRUTHFULNESS
  - operation: modify
    target: INV-DOCTOR-ONBOARDING-INTEGRITY
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Harmonize Agent Plugin Installer with npx skills, Promote 24 Native Clients, Drop Target all and Lifecycle Hooks
