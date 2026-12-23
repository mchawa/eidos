---
type: agent/memory
id: MEM-RUN-EIDOS-PLUGIN-UPDATE-AFTER-6E84
title: Sync installed Agent Skills and root AGENTS.md after skill or block template edits
category: feedback
status: active
summary: "Bump assets/onboarding/VERSION and all 5 skills/*/SKILL.md metadata.version, mirror skills/ to .agents/skills/, and refresh root AGENTS.md."
targets:
  entities:
    - CNT-EIDOS-PLUGIN
  paths:
    - assets/onboarding/**
    - skills/**
verified_at: "2026-12-12"
verified_commit: 81f32c67674c6211e0200e9f5bb4f831cecff892
---
# Memory: Sync installed Agent Skills and root AGENTS.md after skill or block template edits

## Guidance

After modifying skills/** or assets/onboarding/agents-md.md, bump both assets/onboarding/VERSION and metadata.version in all 5 skills/{eidos,eidos-spec,eidos-plan,eidos-ops,eidos-memory}/SKILL.md (SemVer 2.0.0), mirror skills/ into .agents/skills/ (and update skills-lock.json), refresh root AGENTS.md via project_agents_md_block (avoid running eidos init --force in an existing populated repo because --force overwrites eidos/system.md and recreates .gitkeep files), and run uv run pytest --no-cov tests/test_plugin.py -k 'test_bundled_plugin_package_is_valid or test_bundled_skill_size_ceilings or test_bundled_skill_cli_parity or test_skills_and_installed_plugin_parity'. CLI-only releases do not require bumping assets/onboarding/VERSION.

## Why

Top-level skills/ hosts the 5 canonical Eidos Agent Skills distributed via npx skills add mchawa/eidos and uvx npx-skills add mchawa/eidos and is kept in parity with .agents/skills/ and assets/onboarding/VERSION.
