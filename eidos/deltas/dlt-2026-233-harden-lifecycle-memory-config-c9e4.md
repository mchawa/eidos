---
type: delta/mutation
id: DLT-2026-233-HARDEN-LIFECYCLE-MEMORY-CONFIG-C9E4
title: "Harden Changelog, Memory Overlap, Fence Parsing, Audit, Skill Discovery, Archiver, and Config"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate self-repository assumptions and duplicated micro-parsers across lifecycle, memory, plugin onboarding, and config subsystems: enforce ancestry-ordered --merged HEAD changelog tags and -m merge-commit delta resolution, add corpus-size-independent lexical Dice/coverage overlap detection for small repositories, unify CommonMark fence parsing on match_markdown_fence_open across SpecParser/MemoryEngine/AgentOnboarding, remove hardcoded test_audit.py exemptions, exclude eidos/memory/** from --from-diff monorepo routing, discover companion-only Eidos skills, rewrite bare sibling .adoc archive references, fail closed on invalid EIDOS_NO_UPDATE_CHECK, check claude-import opt-out ahead of malformed markers, and reject post-prefix empty design slugs."
mutations:
  - operation: modify
    target: CMP-SPEC-PARSER
    details: "Expose canonical match_markdown_fence_open(line, *, max_indent=None) rejecting backtick info-string backticks and inline ~~~...~~~ spans."
    expect:
      body:
        contains:
          - "match_markdown_fence_open"
  - operation: modify
    target: CMP-CHANGELOG-GENERATOR
    details: "Filter tags to --merged HEAD ordered topologically by commit ancestry with SemVer tie-breaking, resolve merge-commit applied deltas via -m, and strip only SemVer v-prefixes."
    expect:
      body:
        contains:
          - "--merged HEAD"
          - "version-2.0.0"
  - operation: modify
    target: CMP-MEMORY-ENGINE
    details: "Supplement FTS5 BM25 overlap detection with corpus-size-independent lexical Dice/coverage thresholds for small repositories and unify fence parsing on match_markdown_fence_open."
    expect:
      body:
        contains:
          - "DUP_MEMORY_LEXICAL_DICE_THRESHOLD"
          - "SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD"
  - operation: modify
    target: CMP-AGENT-ONBOARDING
    details: "Unify managed-block fence masking on match_markdown_fence_open, prioritize claude-import opt-out before malformed markers, fall back to companion EIDOS_SKILL_NAMES discovery, and fail closed on invalid EIDOS_NO_UPDATE_CHECK."
    expect:
      body:
        contains:
          - "match_markdown_fence_open"
          - "EIDOS_NO_UPDATE_CHECK"
  - operation: modify
    target: CMP-DELTA-AUDITOR
    details: "Remove hardcoded test_audit.py blanket filename exemption while preserving DEC-AUDIT-INDEX-SCOPED-DISCOVERY governed-file boundaries."
    expect:
      body:
        contains:
          - "test_audit.py"
  - operation: modify
    target: CMP-DESIGN-ENGINE
    details: "Reject post-prefix empty alphanumeric slugs for ui-component, screen, client, and flow design blueprints."
    expect:
      body:
        contains:
          - "post-prefix"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Fail closed on malformed EIDOS_NO_UPDATE_CHECK so EIDOS_FORCE_UPDATE_CHECK=1 cannot override an invalid opt-out."
    expect:
      body:
        contains:
          - "EIDOS_NO_UPDATE_CHECK"
  - operation: modify
    target: CMP-CLI-APP
    details: "Expose exclude_memory: bool = False on workspace git-diff routing helpers in _workspace.py."
    expect:
      body:
        contains:
          - "exclude_memory: bool = False"
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
    details: "Pass exclude_memory=True during --from-diff monorepo sub-project routing so uncommitted memory files in another root do not cause multi-subproject routing errors."
    expect:
      body:
        contains:
          - "exclude_memory=True"
  - operation: modify
    target: CAP-SPEC-DELTA-MUTATIONS
    details: "Bump capability version to 2.9.0 and bind INV-LIFECYCLE-MEMORY-CONFIG-HARDENING to tests/test_lifecycle_memory_config_hardening.py::test_inv_lifecycle_memory_config_hardening."
    expect:
      frontmatter:
        version: "2.9.0"
        technical.invariants.id:
          - "INV-LIFECYCLE-MEMORY-CONFIG-HARDENING"
  - operation: add
    target: INV-LIFECYCLE-MEMORY-CONFIG-HARDENING
    details: "Bind INV-LIFECYCLE-MEMORY-CONFIG-HARDENING on CAP-SPEC-DELTA-MUTATIONS to tests/test_lifecycle_memory_config_hardening.py::test_inv_lifecycle_memory_config_hardening."
    expect:
      frontmatter:
        rule: "match_markdown_fence_open"
        test_binding: "tests/test_lifecycle_memory_config_hardening.py::test_inv_lifecycle_memory_config_hardening"
vcs:
  branch: feat/dlt-2026-233-lifecycle-memory-config-hardening
  base_commit: 08adb3fcce523b06d697da67d7c7fd50d2defac4
---
# SpecDelta: Harden Changelog, Memory Overlap, Fence Parsing, Audit, Skill Discovery, Archiver, and Config

## Summary
Addresses all verified Domain 3 findings from the v0.44.0 deep audit by replacing self-repository assumptions and duplicated fence micro-parsers with shared, corpus-size-independent, fail-closed primitives across `CMP-SPEC-PARSER`, `CMP-CHANGELOG-GENERATOR`, `CMP-MEMORY-ENGINE`, `CMP-AGENT-ONBOARDING`, `CMP-DELTA-AUDITOR`, `CMP-DESIGN-ENGINE`, `CMP-REPO-CONFIG`, and `CMP-CLI-MEMORY-COMMANDS`.
