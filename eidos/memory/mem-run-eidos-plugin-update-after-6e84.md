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
verified_at: "2026-12-25"
verified_commit: 984207ec00a17783914c6fdee525ee577012e65f
---
# Memory: Sync installed Agent Skills and root AGENTS.md after skill or block template edits

## Guidance

After modifying skills/** or assets/onboarding/agents-md.md, bump both assets/onboarding/VERSION and metadata.version in all 5 skills/{eidos,eidos-spec,eidos-plan,eidos-ops,eidos-memory}/SKILL.md (SemVer 2.0.0), mirror skills/ into .agents/skills/ (do not hand-edit skills-lock.json; src/eidos/plugin/skills_lock.py was retired in 9f3f3ef and npx skills owns lockfile hashes), refresh root AGENTS.md via project_agents_md_block when assets/onboarding/agents-md.md changes (avoid running eidos init --force in an existing populated repo because --force overwrites eidos/system.md and recreates .gitkeep files), and run uv run pytest --no-cov tests/test_plugin.py -k 'test_bundled_plugin_package_is_valid or test_bundled_skill_size_ceilings or test_bundled_skill_cli_parity or test_skills_and_installed_plugin_parity or test_eidos_plan_skill_blast_radius_reconciliation_rules' plus uv run pytest --no-cov tests/test_docs_sync.py. CLI-only releases do not require bumping assets/onboarding/VERSION.

## Why

Top-level skills/ hosts the 5 canonical Eidos Agent Skills distributed via npx skills add mchawa/eidos and uvx npx-skills add mchawa/eidos and is kept in parity with .agents/skills/ and assets/onboarding/VERSION.
