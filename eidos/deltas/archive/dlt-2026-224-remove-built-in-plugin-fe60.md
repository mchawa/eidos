---
type: delta/mutation
id: DLT-2026-224-REMOVE-BUILT-IN-PLUGIN-FE60
title: "Remove Built-In Plugin CLI, Installer & Validator in Favor of npx skills and Doctor Skew Diagnostics"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate ~3,000 LOC of duplicated multi-harness Agent Skills installation, runtime package validation, and plugin CLI/config/asset scaffolding (src/eidos/plugin/installer.py, src/eidos/plugin/skills_lock.py, src/eidos/plugin/validator.py, src/eidos/cli/plugin_commands.py, plugins/eidos, assets/plugin_reference/, the eidos plugin command group, and the plugin: config section) with zero backward-compatibility shims, flattening wheel onboarding assets to assets/onboarding/{VERSION,agents-md.md}, delegating skill installation exclusively to npx skills (Node) or uvx npx-skills (Python without Node), moving root AGENTS.md / CLAUDE.md managed-block onboarding into eidos init, moving PyPI update-check config to doctor.updates_check, enforcing skills/eidos/ agentskills.io conformance directly in tests/test_plugin.py + CI, and upgrading eidos doctor to report bidirectional CLI-to-skill version skew and optional metadata.min_cli_version mismatches."
tombstone:
  search_tokens:
    - CMP-PLUGIN-INSTALLER
    - CMP-PLUGIN-VALIDATOR
    - CMP-CLI-PLUGIN-COMMANDS
    - INV-PLUGIN-INSTALL-TRUTHFULNESS
    - PluginInstallTarget
    - NATIVE_CUSTOM_SKILLS_DIRS
    - CONCRETE_PLUGIN_TARGETS
    - PluginConfig
    - plugin.updates_check
    - eidos plugin install
    - eidos plugin validate
    - eidos plugin version
    - assets/plugin_reference
    - get_plugin_reference_dir
  allowed_reasons:
    - path: eidos/deltas/
      reason: "Historical SpecDelta records documenting prior plugin installer, validator, asset, and CLI evolution."
    - path: eidos/memory/
      reason: Historical or archived team operational memories.
    - path: eidos/architecture/containers/plugin.md
      pattern: PluginInstallTarget|eidos plugin install|assets/plugin_reference
      reason: "Historical superseded decisions: entries preserved in CNT-EIDOS-PLUGIN frontmatter."
    - path: eidos/architecture/containers/core.md
      pattern: eidos plugin
      reason: Historical DEC-CORE-REPO-CONFIG-YAML-BOUNDARY decision record preserved in CNT-EIDOS-CORE frontmatter.
    - path: CHANGELOG.md
      reason: Generated release history referencing historical SpecDeltas and commits.
    - path: docs/changelog.md
      reason: Generated documentation changelog referencing historical SpecDeltas.
vcs:
  branch: main
  base_commit: e35862aae6c3ffc64554dea33c8e1f9f7ec3832e
mutations:
  - operation: remove
    target: CMP-PLUGIN-INSTALLER
  - operation: remove
    target: CMP-PLUGIN-VALIDATOR
  - operation: remove
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: add
    target: CMP-AGENT-ONBOARDING
    title: AgentOnboarding
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-CLI
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: INV-CLI-INIT-COMMAND-IDEMPOTENCY
  - operation: modify
    target: CMP-CLI-DOCTOR-COMMANDS
  - operation: modify
    target: CMP-REPO-CONFIG
  - operation: modify
    target: CMP-ASSET-LOCATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CNT-EIDOS-VCS
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: remove
    target: INV-PLUGIN-INSTALL-TRUTHFULNESS
  - operation: add
    target: INV-DOCTOR-SKILL-SKEW-DETECTION
  - operation: modify
    target: INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING
  - operation: modify
    target: INV-PLUGIN-MANAGED-BLOCK-SAFETY
  - operation: modify
    target: INV-PLUGIN-SKILL-SIZE-CEILING
  - operation: modify
    target: INV-PLUGIN-SKILL-CLI-PARITY
  - operation: modify
    target: INV-PLUGIN-SKILL-DELTA-RECONCILIATION
  - operation: modify
    target: INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES
  - operation: modify
    target: INV-DOCTOR-ONBOARDING-INTEGRITY
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-ENGINE-GENERICITY
  - operation: modify
    target: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
  - operation: modify
    target: INV-BOUNDARY-PARSER-PROPERTY-FUZZING
  - operation: modify
    target: CAP-SPEC-DELTA-MUTATIONS
  - operation: modify
    target: INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP
  - operation: modify
    target: ARCH-EIDOS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Remove Built-In Plugin CLI, Installer & Validator in Favor of npx skills and Doctor Skew Diagnostics
