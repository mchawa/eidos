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
verified_at: "2026-12-30"
verified_commit: 3c2efbf9d38195dd99495b95a7ada599e96775b0
---
# Memory: Sync installed Agent Skills and root AGENTS.md after skill or block template edits

## Guidance

After modifying skills/** or assets/onboarding/agents-md.md, bump both assets/onboarding/VERSION and metadata.version in all 5 skills/{eidos,eidos-spec,eidos-plan,eidos-ops,eidos-memory}/SKILL.md (SemVer 2.0.0), mirror skills/ into .agents/skills/ (do not hand-edit skills-lock.json; src/eidos/plugin/skills_lock.py was retired in 9f3f3ef and npx skills owns lockfile hashes), refresh root AGENTS.md via project_agents_md_block when assets/onboarding/agents-md.md changes (avoid running eidos init --force in an existing populated repo because --force overwrites eidos/system.md and recreates .gitkeep files), and run uv run pytest --no-cov tests/test_plugin.py tests/test_behavioral_evals.py tests/test_docs_sync.py (plus optional live agy A/B evals via uv run python -m tests.skill_evals run --tier all --agent agy --compare-ref main). CLI-only releases do not require bumping assets/onboarding/VERSION.

## Why

Top-level skills/ hosts the 5 canonical Eidos Agent Skills distributed via npx skills add mchawa/eidos and uvx npx-skills add mchawa/eidos and is kept in parity with .agents/skills/ and assets/onboarding/VERSION.
