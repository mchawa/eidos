---
type: tech/container
id: CNT-EIDOS-PLUGIN
title: "Eidos Agent Plugin & Extension Manager"
status: active
container_type: "library"
runtime: "Python 3.12 / orjson / agentskills.io"
source_path:
  - "src/eidos/__init__.py"
  - "src/eidos/plugin"
  - "assets/onboarding"
  - "skills"

domain: DOM-AGENT-INTELLIGENCE
tier: extensibility

decisions:
  - id: DEC-PLUGIN-STOP-SCOPED-DRIFT-GATE
    title: "Execute Full Spec-to-Code Drift Gate Strictly on Stop Instead of Per-Turn PostInvocation"
    decision: "Scope eidos-drift-gate in hooks.json and hooks.py exclusively to the Stop lifecycle event."
    rationale: "Running full detect_drift after every intermediate agent turn (PostInvocation) during multi-step coding workflows adds per-turn latency, wastes context tokens, and injects distracting drift notices before the agent has finished editing code and tests."
    rejected_alternatives:
      - option: "Retain PostInvocation drift hook with working-tree digest short-circuiting in hook-state.json"
        reason_rejected: "Even with clean-state digest caching, every code edit dirties the working tree and triggers full detect_drift and ephemeral prompt injection on every intermediate turn until specs are updated."
    graduated_from: DLT-2026-087
  - id: DEC-PLUGIN-STATELESS-SINGLE-STOP-HOOK
    title: "Unify Agent Lifecycle Hooks into a Single Stateless Stop Hook Emitting Non-Blocking System Warnings"
    decision: "Consolidate lifecycle hooks into a single Stop hook ('eidos-drift-gate' invoking 'eidos hook') that runs detect_drift(uncommitted=True) once on Stop and returns {'decision': 'allow'} when clean or {'decision': 'allow', 'systemMessage': '...'} when validation, invariant, or drift issues exist—eliminating PreToolUse/PostToolUse interception, custom SQLite snapshot caching, SHA-256 file hashing, and local stop-gate cache files."
    rationale: "detect_drift() already executes SpecValidator().validate_directory() and invariant test-binding verification alongside Git diff ownership checks, making a separate lint hook command 100% redundant. Furthermore, returning 'decision: allow' with a structured 'systemMessage' warning on Stop makes the hook completely stateless (~65 lines of Python), eliminates infinite agent retry loops across harnesses that do not send stop_hook_active, and removes ~750 lines of tool-payload normalization, in-memory edit simulation, SQLite snapshot serialization, and SHA-256 fingerprint state management."
    rejected_alternatives:
      - option: "Maintain separate lint and drift hook commands on Stop with a SQLite validation snapshot cache"
        reason_rejected: "detect_drift() already runs SpecValidator().validate_directory(); running two Stop hooks required 100 lines of raw SQLite caching in hooks.py just to avoid validating eidos/ twice."
      - option: "Retain PreToolUse and PostToolUse per-edit hooks"
        reason_rejected: "Spawns Python subprocesses on every intermediate file edit and required ~100 lines of brittle in-memory string replacement simulation."
      - option: "Block Stop with decision: continue and track SHA-256 failure fingerprints in a local JSON cache file"
        reason_rejected: "Requires stateful cache files, file hashing, and TTL/session tracking, and still forces unwanted extra agent turns when the user asks a question in a dirty working tree."
    graduated_from: DLT-2026-094
  - id: DEC-PLUGIN-CLAUDE-PROJECT-NATIVE
    title: "Use Project-Native .claude/skills/ and .claude/settings.json Instead of .claude/plugins/eidos/"
    decision: "Configure PluginInstallTarget.CLAUDE to install the 4 Eidos skills directly into .claude/skills/<skill>/SKILL.md, register the stateless Eidos Stop hook in .claude/settings.json under hooks.Stop, import the shared root AGENTS.md block through a one-line '@AGENTS.md' claude-import managed block in root CLAUDE.md (skipped when the user's CLAUDE.md already imports it), and track managed files in .claude/.eidos-manifest.json without creating .claude/plugins/eidos/ or extra slash commands."
    rationale: "Claude Code automatically discovers project-scoped skills in .claude/skills/ with progressive disclosure and executes lifecycle hooks registered in .claude/settings.json under hooks.Stop with zero extra CLI flags or workspace marketplace trust prompts. Conversely, Claude Code does not auto-load .claude/plugins/eidos/ or recognize 'plugins: [{\"path\": ...}]' in .claude/settings.json."
    rejected_alternatives:
      - option: "Hybrid .claude/plugins/eidos/ bundle plus flat .claude/skills/ copies"
        reason_rejected: "Splits the plugin from its skills, writes non-existent 'plugins' and 'enabledPlugins' keys into .claude/settings.json, and leaves .claude/plugins/eidos/hooks.json and commands/*.md unloaded."
      - option: "Local directory marketplace via .claude/plugins/.claude-plugin/marketplace.json and extraKnownMarketplaces"
        reason_rejected: "Requires generating synthetic marketplace catalog boilerplate and interactive workspace marketplace trust approval when native .claude/skills/ and .claude/settings.json hooks work out-of-the-box."
      - option: "Duplicate slash commands (.claude/commands/eidos/*.md) alongside .claude/skills/"
        reason_rejected: "Claude Code unifies slash commands and skills where .claude/skills/<name>/SKILL.md is already invokable and auto-discovered via progressive disclosure, making extra wrapper commands redundant."
    graduated_from: DLT-2026-117-CONFIGURE-PROJECT-4B01
  - id: DEC-PLUGIN-AGENTS-MD-MANAGED-BLOCK
    title: "Project One Canonical Eidos Block into Root AGENTS.md Instead of Per-Harness Rule Files"
    decision: "Every install target upserts a single named, hash-stamped, target-owned, marker-delimited 'agents-md' block into the repository's root AGENTS.md through one shared helper (managed_block.upsert_managed_block). Claude Code is bridged with a CLAUDE.md '@AGENTS.md' import block, and Aider is bridged by adding AGENTS.md to read: in .aider.conf.yml. No per-harness rule or instruction files are written, and no migration or uninstall cleanup is performed for files written by earlier releases."
    rationale: "AGENTS.md is the one instruction channel loaded by every supported harness (7 natively, 2 via a 1-line bridge), so it replaces 9 divergent hand-maintained copies with 1. Marker blocks let Eidos coexist with user-authored content, the LF-normalized hash makes hand edits detectable instead of silently clobbered, and sorted targets=<target>:<skills-dir> pairs let several harnesses share one deterministic block."
    rejected_alternatives:
      - option: "Eidos owns the whole AGENTS.md"
        reason_rejected: "Users keep their own build commands, conventions, and team notes in AGENTS.md."
      - option: "Separate AGENTS.eidos.md included from AGENTS.md"
        reason_rejected: "AGENTS.md has no cross-harness include syntax, so most harnesses would never load it."
      - option: "Keep per-harness rule files (Cursor .mdc, Cline/Kilo rules, Codex rules, Copilot instructions)"
        reason_rejected: "Hand-maintained copies with refresh bugs and unnecessary dot-file duplication."
      - option: "Version stamp in the begin marker"
        reason_rejected: "Would rewrite every user repository on every Eidos release even when the block content is unchanged."
      - option: "Migrate and clean up legacy bridges, and remove blocks on uninstall"
        reason_rejected: "Backward compatibility is not a goal and leftover files are acceptable; fresh-install correctness is the only requirement."
    graduated_from: DLT-2026-121-SLIM-AGENT-791B
  - id: DEC-PLUGIN-SKILLS-SELF-CONTAINED
    title: "Keep the 4 Bundled Skills Self-Contained and Optimize Only In Place"
    decision: "Each bundled SKILL.md carries its full instructions, templates, and examples. Optimization is limited to in-place tightening (trigger-focused descriptions of at most 400 characters, no intra-skill restatements, compact tables), guarded by no-growth word ceilings (INV-PLUGIN-SKILL-SIZE-CEILING) and skill-to-CLI parity (INV-PLUGIN-SKILL-CLI-PARITY)."
    rationale: "Only skill descriptions are loaded in every session, so body size is a minor per-session cost, and EXP-2026-007 linked the self-contained 4-skill topology to Regime 2 compliance (100% SKILL.md discovery, 90.5% eidos drift, 87.5% eidos context). Splitting content out would trade a small token saving for a new pull-based failure mode."
    rejected_alternatives:
      - option: "Progressive disclosure via references/*.md files"
        reason_rejected: "Agents would have to decide to open another file (the same pull-based weakness behind the eidos context gap); skipped templates raise schema-error rates; some harnesses need an explicit /read per file; no measured problem justifies the risk."
      - option: "Split into more micro-skills"
        reason_rejected: "Regime 1 (14 skills) measured 26.2% pre-edit eidos context compliance."
      - option: "Single mega-skill"
        reason_rejected: "Increases the activated payload for every task."
    graduated_from: DLT-2026-121-SLIM-AGENT-791B
  - id: DEC-PLUGIN-HOOK-CAPABLE-TARGETS
    title: "Opt-In Native Stop Hooks (--hooks), Doctor Hook Health Verification, and Stateless 1-Turn Continuation Across Hook-Capable Agent Targets"
    decision: "Support all 9 agent plugin targets (antigravity, claude, cursor, aider, cline, kilocode, open-code, codex, copilot, plus all) for skills and AGENTS.md projection while wiring native Stop / PreToolUse hooks (.agents/hooks.json for Antigravity, .claude/settings.json for Claude Code, .cursor/hooks.json with loop_limit: 1 for Cursor, .clinerules/hooks/PreToolUse for Cline, .github/hooks/hooks.json for GitHub Copilot, and .codex/hooks.json for OpenAI Codex) only when --hooks is opted in on 'eidos plugin install' (disabled by default, recorded in .eidos-manifest.json, preserved automatically on 'eidos plugin update', and inspected by 'eidos doctor'), and emit client-aware 1-turn continuation payloads in handle_stop_hook() gated by each client's in-memory stdin retry counter (executionNum/terminationReason, loop_count/status, hookName, and stop_hook_active / stopHookActive)."
    rationale: "Each hook-capable AI coding harness loads its own native project hook file (.agents/hooks.json for Antigravity, .claude/settings.json for Claude Code, .cursor/hooks.json for Cursor, .clinerules/hooks/PreToolUse for Cline, .github/hooks/hooks.json for GitHub Copilot, and .codex/hooks.json for OpenAI Codex). Making hook installation opt-in via --hooks on 'eidos plugin install' avoids forcing Stop hooks into project settings unless requested, allows 'eidos plugin update' to preserve the installed state, and lets 'eidos doctor' distinguish intentionally omitted hooks from broken/missing hooks."
    rejected_alternatives:
      - option: "Install Stop hooks unconditionally by default without an opt-in --hooks flag"
        reason_rejected: "Teams that want only skills and AGENTS.md should not have Stop hooks forced into project settings unless --hooks is explicitly requested, and eidos doctor must distinguish intentionally disabled hooks from broken/missing hooks."
      - option: "Emit a single {'decision': 'allow', 'systemMessage': '...'} payload across all clients or track retry counts in a local state file"
        reason_rejected: "OpenAI Codex rejects 'decision: allow' under StopCommandOutputWire, Antigravity/Cursor/Cline/Copilot ignore systemMessage on Stop, and local retry state files collide across concurrent conversations when every supported client already passes an in-memory retry counter on stdin."
    graduated_from: DLT-2026-128-OPTIMIZE-AGENT-21CC
  - id: DEC-PLUGIN-SKILLS-ONLY-ALL-TARGETS
    title: "Standardize All 9 Agent Targets on Agent Skills (agentskills.io) Without Plugin Bundle Manifests"
    decision: "Project the 4 Eidos workflow skills exclusively as Agent Skills (agentskills.io) across three canonical directories—.agents/skills/<skill>/SKILL.md for Antigravity, Cursor, GitHub Copilot, OpenAI Codex, Cline, Kilo Code, and OpenCode, .claude/skills/<skill>/SKILL.md for Claude Code, and .aider/skills/<skill>/SKILL.md for Aider—wire Antigravity's opt-in Stop hook directly to .agents/hooks.json (eidos-drift-gate.Stop), and validate SKILL.md frontmatter, hooks.json, and SemVer-normalized eidos.__version__ directly without separate plugin bundle manifests or schemas."
    rationale: "All 7 cross-agent harnesses (Antigravity, Cursor, GitHub Copilot, OpenAI Codex, Cline, Kilo Code, and OpenCode) natively discover workspace skills at .agents/skills/<skill>/SKILL.md, and Antigravity natively discovers workspace hooks at .agents/hooks.json. Standardizing all 7 onto .agents/skills/ eliminates duplicate skill trees inside .agents/ when multiple harnesses are installed, removes redundant manifest/schema files, and derives bundled package versions from a single source of truth (eidos.__version__)."
    rejected_alternatives:
      - option: "Maintain separate plugin bundle directories alongside .agents/skills/ for a subset of targets"
        reason_rejected: "Duplicates all 4 skill directories inside .agents/ when targets from both groups are installed and requires maintaining separate manifest and JSON schema files that no client needs once .agents/skills/ and native hook paths are used."
    graduated_from: DLT-2026-130-USE-AGENT-DA30
  - id: DEC-PLUGIN-DELTA-BLAST-RADIUS-RECONCILIATION
    title: "Symmetric Bottom-Up Implementation-Plan Reconciliation and Pre-Presentation 5-Dimension Self-Review in Bundled Skills"
    decision: "Enforce symmetric SpecDelta authoring and mandatory pre-presentation 5-Dimension self-review rules in bundled eidos-plan and eidos skills—bottom-up quoted-glob/comma 'eidos context -f' reconciliation of Implementation Plan files, 1-hop ownership + design/* coverage excluding SYS-*/ARCH-*, inline '(covered via parent CNT-*)' and '(body-only; no spec mutation)' annotations to prevent UNMODIFIED failures, INV-* test pairing, live CLI/workspace verification, and compliant few-shot templates—while keeping post-implementation AST drift and baseline digest checks in eidos drift and eidos delta verify."
    rationale: "Eliminates recurring '[BLOCKER] Unauthorized Blast Radius' and UNMODIFIED verification catch-22s before a SpecDelta is presented, without false-positive regex path extraction on free-form prose."
    rejected_alternatives:
      - option: "Regex-parse file paths from Implementation Plan prose in SpecValidator"
        reason_rejected: "Free-form plan prose legitimately cites context/caller files, parent-covered files, and body-only/non-code files whose unmodified specs would fail eidos delta verify (UNMODIFIED)."
      - option: "Allow SYS-* or ARCH-* to wildcard-cover CNT-*/CMP-* code in eidos drift"
        reason_rejected: "Bypassing container/component ownership defeats C4 boundary governance (INV-DRIFT-DIFF-AWARE-COVERAGE)."
    graduated_from: DLT-2026-129-ENFORCE-IMPLEMENTATION-B428
  - id: DEC-PLUGIN-TURN-SCOPED-STOP-GATE
    title: "Scope Agent Stop Hook Drift Enforcement to Session-Modified Files and Cancellable Completion Events"
    decision: "Record an ephemeral working-tree baseline snapshot (git status --porcelain=v1 -z + SHA-256 digests under gitignored eidos/.cache/hook_baselines/) keyed by client session/conversation ID on SessionStart / UserPromptSubmit (falling back to full uncommitted drift when no session baseline exists), short-circuit Stop hook drift blocking when zero governed files changed relative to the session baseline, honor both snake_case stop_hook_active and camelCase stopHookActive retry flags, and bind Cline's completion gate to .clinerules/hooks/PreToolUse filtered strictly to tool == 'attempt_completion'."
    rationale: "Running detect_drift(uncommitted=True) unconditionally on Stop hijacks read-only Q&A turns whenever a developer already has uncommitted WIP on disk, camelCase stopHookActive omission causes infinite agentStop loops in GitHub Copilot, and Cline's legacy completion notification is non-cancellable whereas PreToolUse gated on attempt_completion cancels premature completion without spawning drift checks on intermediate file edits."
    rejected_alternatives:
      - option: "Run detect_drift(uncommitted=True) unconditionally on every Stop event"
        reason_rejected: "Blocks zero-edit Q&A and architectural discussion turns whenever the developer's working tree is already dirty."
      - option: "Intercept all Cline PreToolUse tool calls for drift checking"
        reason_rejected: "Violates DEC-PLUGIN-STOP-SCOPED-DRIFT-GATE by running drift checks on intermediate edit tools instead of only at task completion (attempt_completion)."
    graduated_from: DLT-2026-131-RESTORE-ONBOARDING-3D6A
  - id: DEC-PLUGIN-DEDICATED-MEMORY-SKILL
    title: "Ship eidos-memory as a Dedicated 5th Bundled Skill (<=450 Words) with a Compact AGENTS.md Capture Trigger"
    decision: "Bundle eidos-memory as the 5th self-contained workflow skill under assets/plugin_reference/skills/eidos-memory/SKILL.md (enforced ceiling <= 450 words) alongside a concise capture-and-disclosure trigger in assets/plugin_reference/agents-md/block.md (<= 250 template / <= 320 rendered words) and a 1-line companion pointer in eidos/SKILL.md while keeping all 4 existing skills within their original no-growth word ceilings (eidos <= 2050, eidos-spec <= 2250, eidos-plan <= 1650, eidos-ops <= 850)."
    rationale: "eidos/SKILL.md sits at 2,049/2,050 words (1 word of headroom), so inlining the team memory protocol would overflow by +270 words; isolating eidos-memory preserves progressive disclosure, satisfies INV-PLUGIN-SKILL-SIZE-CEILING across every existing skill, and measured 10/10 save-vs-skip precision/recall and 100% disclosure compliance in EXP-2026-012 Spike 4."
    rejected_alternatives:
      - option: "Inline the full team memory protocol into eidos/SKILL.md and raise its ceiling above 2,050 words"
        reason_rejected: "Bloats the master skill loaded on every coding task even when no memory capture or audit is occurring."
    graduated_from: EXP-2026-012
  - id: DEC-PLUGIN-DECOUPLED-VERSION
    title: "Version the Bundled Agent Skills Package Independently via assets/plugin_reference/VERSION"
    decision: "Store an independent SemVer 2.0.0 version (starting at 1.0.0) in plain-text assets/plugin_reference/VERSION, read by get_bundled_plugin_version() and validated directly by validate_plugin_package(), while resolving the PyPI eidos-ai CLI version separately via get_cli_release_semver() for pinned uvx hook execution."
    rationale: "Lockstep coupling to eidos.__version__ forced a .agents/.eidos-manifest.json bump on every CLI-only patch release and caused blocking 'outdated' failures in eidos doctor across downstream repositories even when bundled skills, hooks, and AGENTS.md templates were byte-for-byte unchanged. Starting at 1.0.0 cleanly supersedes legacy 0.x.y manifests once while respecting DEC-PLUGIN-SKILLS-ONLY-ALL-TARGETS (no plugin bundle manifest)."
    rejected_alternatives:
      - option: "Keep bundled plugin version lockstep-tied to eidos.__version__"
        reason_rejected: "Forces per-release manifest commits and unnecessary 'eidos plugin update' churn in every consumer repository on CLI-only releases."
      - option: "Keep lockstep versioning but suppress 'outdated' when skill SHA-256 hashes match"
        reason_rejected: "Leaves installed_version and bundled_version visibly mismatched in doctor/version output and does not track independent SemVer evolution of the Agent Skills bundle."
    graduated_from: DLT-2026-183-DECOUPLE-BUNDLED-07A1
  - id: DEC-PLUGIN-MONOREPO-ROOT-ROUTING
    title: "Pair Monorepo Sub-Project Scoping Guidance in Root AGENTS.md/Skills with Multi-Subproject CLI & Stop Hook Routing"
    decision: "Keep a single root AGENTS.md and .agents/skills/ installation per monorepo (per DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS), add explicit '-p <subproject>/eidos' scoping rules to assets/plugin_reference/agents-md/block.md and bundled skills (eidos, eidos-plan, eidos-memory) within INV-PLUGIN-SKILL-SIZE-CEILING (bumping assets/plugin_reference/VERSION to 1.1.0), and pair that prompt guidance with deterministic CLI path/diff auto-routing, fail-closed discovered_subprojects error hints, and multi-subproject Stop hook evaluation across both subproject-only and root+subproject layouts."
    rationale: "Because AI coding agents open monorepos at <git_root>, relying solely on prompt instructions leaves a false-green drift/hook blind spot when a root eidos/ exists alongside nested sub-projects, while relying solely on CLI routing leaves non-path commands like 'eidos index search' ambiguous. Combining concise root AGENTS.md/skill rules with deterministic CLI routing and multi-subproject hook evaluation closes both gaps without duplicating skills across sub-projects."
    rejected_alternatives:
      - option: "Install separate AGENTS.md and .agents/skills/ copies inside every monorepo sub-project"
        reason_rejected: "Violates DEC-CORE-MONOREPO-ISOLATED-SUBPROJECTS, duplicates skills across every package, and fails on coding harnesses that only load root workspace AGENTS.md and .agents/skills/."
      - option: "Prompt-only guidance in AGENTS.md without CLI or Stop hook multi-subproject awareness"
        reason_rejected: "Agents still hit silent false-green root 'eidos drift' results in hybrid monorepos and empty root 'eidos/.cache/index.db' caches in rootless monorepos whenever '-p' is omitted."
    graduated_from: DLT-2026-184-ADD-MONOREPO-MULTI-EIDOS-5FB7
  - id: DEC-PLUGIN-SINGLE-UNIFIED-SKILL
    title: "Consolidate the 5 Bundled Skills into a Single Unified eidos Skill with Progressive References"
    decision: "Supersede DEC-PLUGIN-SKILLS-SELF-CONTAINED and DEC-PLUGIN-DEDICATED-MEMORY-SKILL by merging the 5 bundled skills into a single agentskills.io skill at assets/plugin_reference/skills/eidos/ (SKILL.md <= 2050 words, description <= 400 chars) with 1-level-deep on-demand guides under references/{setup,spec,plan,ops,memory}.md (retaining per-file word ceilings of <= 650, <= 2250, <= 1650, <= 850, and <= 450 words), setting ACTIVE_EIDOS_SKILLS = frozenset({'eidos'}), bumping assets/plugin_reference/VERSION to 2.0.0, recursively verifying SKILL.md and references/*.md in version status checks, validating 1-level-deep references/ links in validate_plugin_package, and keeping consumer updates fresh-install only without deleting legacy skill directories."
    rationale: "A single top-level eidos skill eliminates startup catalog clutter across all 9 coding harnesses, guarantees core eidos context and eidos drift guardrails always activate first before specialized workflows, and directly follows the agentskills.io 3-stage progressive disclosure architecture while preserving all existing per-document no-growth word ceilings."
    rejected_alternatives:
      - option: "Retain 5 separate top-level skills (eidos, eidos-spec, eidos-plan, eidos-ops, eidos-memory)"
        reason_rejected: "Adds 5 entries to every harness's startup skill catalog and allows companion skills to activate without loading the master eidos workflow guardrails."
      - option: "Concatenate all 5 skills into one flat SKILL.md without references/"
        reason_rejected: "Produces an ~880-line (~7,400-word) SKILL.md that exceeds the agentskills.io 500-line / 5,000-token progressive disclosure ceiling on every task."
      - option: "Auto-delete legacy eidos-{spec,plan,ops,memory} directories during eidos plugin update"
        reason_rejected: "Follows the fresh-install-only precedent of DEC-PLUGIN-AGENTS-MD-MANAGED-BLOCK to avoid destructive migration heuristics in consumer repositories."
    graduated_from: DLT-2026-189-MERGE-BUNDLED-8CDC
  - id: DEC-PLUGIN-SKILLS-LOCK-AND-CLI-DELEGATION
    title: "Harmonize Agent Plugin Installer with npx skills and Root skills-lock.json"
    decision: "Replace .eidos-manifest.json with root skills-lock.json (vercel-labs/skills SHA-256 compute_skill_folder_hash preserving third-party skills), read versions from eidos/SKILL.md metadata.version, delegate to npx-skills/npx skills with offline pure-Python fallback, and symlink custom skill dirs to canonical .agents/skills/eidos/ (--copy fallback)."
    rationale: "Unifies eidos plugin with npx skills add mchawa/eidos without bundling a 124 MB embedded Node wheel, preserves offline/air-gapped installs, and removes proprietary dot-files."
    rejected_alternatives:
      - option: "Keep .eidos-manifest.json alongside skills-lock.json"
        reason_rejected: "Duplicates installation state and breaks skills-lock.json computedHash parity."
      - option: "Add npx-skills as a mandatory core dependency"
        reason_rejected: "Bundles a 124 MB platform-specific native Node binary into every CLI install."
    graduated_from: DLT-2026-190-HARMONIZE-AGENT-PLUGIN-INSTALLER-9A6D
  - id: DEC-PLUGIN-REMOVE-LIFECYCLE-HOOKS-AND-EXPAND-SKILLS-CLIENTS
    title: "Remove Agent Lifecycle Hooks, Promote 24 Native Targets, and Drop Target 'all'"
    decision: "Drop lifecycle hooks completely (hooks.py, hook_adapters.py, hooks.json, eidos hook, --hooks/--no-hooks, --launcher, plugin.hooks.*, plugin.launcher, EIDOS_HOOKS_ENABLED), remove target 'all', promote all 24 coding assistants to native PluginInstallTarget entries (10 universal .agents/skills + 14 custom-dir symlinks including kilocode, windsurf, roo, goose, continue, kiro-cli, junie, trae, augment, devin, openhands, qwen-code), require npx-skills/npx (add + remove) for other external skills.sh slugs, and bump plugin VERSION to 3.0.0."
    rationale: "Eliminates ~1,500 lines of brittle vendor-specific hook schemas and W013 audit noise, treats all 24 supported assistants as first-class native Eidos targets offline and online, avoids polluting repos with 15 dot-directories from 'all', and delegates long-tail slugs to npx skills."
    rejected_alternatives:
      - option: "Retain opt-in --hooks and eidos hook across 6 clients"
        reason_rejected: "Requires maintaining divergent vendor hook schemas and triggers W013 security-audit noise."
      - option: "Keep 'all' target across 24 native clients"
        reason_rejected: "Installing 'all' would create 15 client dot-directories in a repository when teams use 1-3 harnesses."
    graduated_from: DLT-2026-190-HARMONIZE-AGENT-PLUGIN-INSTALLER-9A6D
  - id: DEC-PLUGIN-DELEGATE-SKILL-INSTALL-TO-NPX-SKILLS
    title: "Delegate Agent Skill Installation Exclusively to npx skills and Surface Bidirectional Skew in eidos doctor"
    decision: "Delete the built-in 24-harness Python plugin installer (installer.py, skills_lock.py, obsolete plugins/eidos symlink, and legacy plugin reference assets), the entire 'eidos plugin' CLI command group (plugin_commands.py), the runtime package validator (validator.py — keeping skills/eidos/ agentskills.io conformance validation in tests/test_plugin.py), and the 'plugin:' config section (moving PyPI update checks to doctor.updates_check / DoctorConfig) with zero backward-compatibility shims; flatten wheel onboarding assets into assets/onboarding/ (VERSION and agents-md.md via get_onboarding_assets_dir); distribute top-level skills/eidos/ exclusively via 'npx skills add mchawa/eidos' (Node) or 'uvx npx-skills add mchawa/eidos' (Python without Node); consolidate CNT-EIDOS-PLUGIN runtime modules into CMP-AGENT-ONBOARDING (agents_md.py, managed_block.py, version.py) wired into 'eidos init --agents-md/--no-agents-md' for target-free root AGENTS.md (without skill install instructions) and conditional CLAUDE.md projection; and enforce deterministic bidirectional skill/CLI skew diagnostics (not_installed -> invalid -> cli_too_old -> outdated -> newer -> up_to_date, supporting optional metadata.min_cli_version) in 'eidos doctor' while keeping metadata.min_cli_version at or below the latest tagged release during .devN editable development."
    rationale: "Re-implementing vercel-labs/skills across 24 harness layouts required ~2,500 LOC of symlink/junction/lockfile/YAML code and duplicated 'npx skills add mchawa/eidos' / 'uvx npx-skills add mchawa/eidos'. Keeping root AGENTS.md projection in 'eidos init', bidirectional skew detection in 'eidos doctor', and skills/eidos/ conformance checks in pytest eliminates redundant runtime CLI/validator surfaces while preserving strict guardrails."
    rejected_alternatives:
      - option: "Keep the 24-harness Python installer and skills-lock.json writer inside Eidos"
        reason_rejected: "Duplicates upstream vercel-labs/skills with ongoing client-directory churn and high symlink/lockfile maintenance cost."
      - option: "Add PyPI npx-skills as a required dependency in pyproject.toml"
        reason_rejected: "Bundles 28.8-43.4 MiB platform-specific embedded Node.js wheels (~10x larger than eidos-ai), ships no sdist or musllinux/Alpine wheels, lags upstream npm skills by months, and lacks PyPI author/project provenance metadata."
      - option: "Drop root AGENTS.md managed-block projection completely"
        reason_rejected: "npx skills installs on-demand SKILL.md files only and does not project unconditional root AGENTS.md guardrails or monorepo sub-project scoping lists."
    graduated_from: DLT-2026-224-REMOVE-BUILT-IN-PLUGIN-FE60
  - id: DEC-PLUGIN-MULTI-SKILL-CATALOG
    title: "Restore 5-Skill Top-Level Agent Skills Catalog Under skills/ for Native skills.sh Multi-Skill Distribution"
    decision: "Supersede DEC-PLUGIN-SINGLE-UNIFIED-SKILL by restoring the 5 top-level agentskills.io skills under skills/ (eidos <= 2050 words, eidos-spec <= 2250, eidos-plan <= 1650, eidos-ops <= 850, eidos-memory <= 450, each description <= 400 chars) while retaining skills/eidos/references/setup.md (<= 650 words) for one-off CLI/repo bootstrap, expanding CNT-EIDOS-PLUGIN source_path to skills, bumping assets/onboarding/VERSION and all 5 SKILL.md metadata.version fields to 5.0.0, keeping external distribution exclusively via npx skills add mchawa/eidos / uvx npx-skills add mchawa/eidos, and extending CMP-AGENT-ONBOARDING skew detection (EIDOS_SKILL_NAMES) to evaluate eidos/SKILL.md plus any installed sibling companion eidos-* skills."
    rationale: "Pull-based references/*.md files under a single eidos skill caused coding agents to skip opening specialized spec, SpecDelta, ops, and memory guides in practice, whereas EXP-2026-007 and DEC-PLUGIN-SKILLS-SELF-CONTAINED showed a cohesive 4-5 skill topology yields reliable harness-native trigger discovery without 14-skill fragmentation. Because skills.sh natively discovers and installs multiple skills under top-level skills/<name>/SKILL.md, restoring the 5-skill layout eliminates reference-skipping while keeping external skills.sh distribution and eidos doctor skew checks intact."
    rejected_alternatives:
      - option: "Retain single unified skills/eidos/ with 5 references/*.md files"
        reason_rejected: "Relies on agents making a secondary pull decision to open reference files, reducing compliance on specialized spec, SpecDelta, ops, and memory workflows."
      - option: "Promote setup.md to a 6th top-level eidos-setup skill"
        reason_rejected: "Clutters every session's startup skill catalog with a one-off installation guide when keeping references/setup.md inside eidos preserves setup discoverability and exercises 1-level-deep references/ conformance checks."
    graduated_from: DLT-2026-225-RESTORE-MULTI-SKILL-AGENT-8B82
  - id: DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES
    title: "Add Opt-In Zero-Repo Comprehension Check and Pre-Draft/Post-Revision YAGNI Zoom-Out Gate to eidos-plan"
    decision: "Extend skills/eidos-plan/SKILL.md in place (tightening §1-§3 to stay within the existing 1,650-word INV-PLUGIN-SKILL-SIZE-CEILING budget) with a Pre-Draft YAGNI / Zoom-Out check in §2.2 and §3.1 Complementary Lenses (an opt-in Zero-Repo Comprehension Check passing strictly dlt-*.md alone with zero repo files, zero eidos context slices, and zero conversation history plus a zero-context self-read fallback, and a post-revision YAGNI Zoom-Out anti-bloat pass), add a concise Workflow B pointer in skills/eidos/SKILL.md (<= 2,050 words), and bump assets/onboarding/VERSION plus all 5 skills/*/SKILL.md metadata.version fields from 6.0.1 to 6.1.0."
    rationale: "Live codebase familiarity lets reviewers silently fill gaps in a SpecDelta while 5-Dimension critic revisions can introduce speculative complexity. Keeping Zero-Repo Comprehension strictly opt-in for large, cross-container, breaking-contract, or high-ambiguity SpecDeltas and embedding the compact YAGNI Zoom-Out Gate directly inside eidos-plan closes both blind spots at zero extra CLI/LLM runtime cost while respecting DEC-PLUGIN-MULTI-SKILL-CATALOG and INV-PLUGIN-SKILL-SIZE-CEILING."
    rejected_alternatives:
      - option: "Require a mandatory multi-stage 10-subagent review pipeline on every SpecDelta"
        reason_rejected: "Imposes excessive token and latency overhead on routine or low-ambiguity SpecDeltas when opt-in Zero-Repo Comprehension plus lightweight pre-draft/post-revision YAGNI pruning targets high-risk ambiguity directly."
      - option: "Move the new review lenses into a pull-based references/*.md file or raise the 1,650-word eidos-plan ceiling"
        reason_rejected: "Pull-based reference files are skipped in practice (DEC-PLUGIN-MULTI-SKILL-CATALOG), and tightening existing prose absorbs the lenses cleanly within the existing INV-PLUGIN-SKILL-SIZE-CEILING budget."
    graduated_from: DLT-2026-247-ADD-ZERO-REPO-COMPREHENSION-9658
  - id: DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS
    title: "Add Dual-Tier AI Agent Skill Behavioral Eval Harness Under tests/skill_evals/ Powered First-Class by Antigravity (agy)"
    decision: "Host the declarative dual-tier skill behavioral eval suite under tests/skill_evals/ (scenarios.yaml, models.py, sandbox.py, adapters.py, grader.py, runner.py, __main__.py) alongside fast offline PR CI contract tests in tests/test_behavioral_evals.py (INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS, 5 core tokens with a skill-free module stem so INV-PLUGIN-SKILL-SIZE-CEILING is never evicted from skills/**/*.md guardrails slices), powered first-class by Antigravity CLI (agy) headless mode (--output-format json --json-schema for Tier 1 decision evals and neutral-dir LLM-as-a-Judge; --output-format stream-json --dangerously-skip-permissions for Tier 2 isolated Git sandboxes) plus a pluggable --agent-cmd adapter and offline grade --scenario <id> <transcript.jsonl> replay, with A/B --compare-ref (git archive) and --ablate benchmarking."
    rationale: "Static anchor and CLI-parity tests verify prompt syntax but cannot prove real coding agents obey workflow ordering, Zero-Repo Comprehension, YAGNI Zoom-Out, or memory save-vs-skip rules after prompt edits. Hosting the harness under tests/skill_evals/ keeps npx skills consumer installs clean, reuses tests/ci_plan.py Section 12 and eidos drift test classification, keeps src/eidos/ and pyproject.toml 100% compliant with POL-ZERO-AI-CALL-DEPENDENCY (stdlib subprocess wrapping agy headless mode with zero AI SDK dependencies), and keeps PR CI fast and offline while enabling real-AI regression benchmarking on demand."
    rejected_alternatives:
      - option: "Store TEST.md behavioral eval fixtures inside skills/<name>/ or grade only hardcoded mock transcripts"
        reason_rejected: "Fixtures under skills/ leak into consumer npx skills installs and .agents/skills/ mirrors, while mock-only transcripts only self-test regexes without measuring whether real LLMs obey SKILL.md."
      - option: "Add Python LLM SDK dependencies (openai/anthropic/google-genai) to pyproject.toml"
        reason_rejected: "Violates POL-ZERO-AI-CALL-DEPENDENCY (tests/test_policy_zero_ai.py) when wrapping Antigravity CLI (agy) headless mode via stdlib subprocess provides native structured JSON output, tool-call NDJSON streaming, and cached authentication with zero added dependencies."
    graduated_from: DLT-2026-248-ADD-DETERMINISTIC-SKILL-BEHAVIORAL-4EA7

contracts:
  provides: []
  consumes: []
---
# Container: Eidos Agent Plugin & Extension Manager (C4 Level 2 Container)

## Architectural Boundary
This container represents the Agent Onboarding and Skew Diagnostics subsystem under `src/eidos/plugin/`, `assets/onboarding/` (`VERSION` and `agents-md.md`), and canonical top-level `skills/` (`eidos`, `eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`). Agent Skill installation and updates are delegated exclusively to `npx skills add mchawa/eidos` (Node) or `uvx npx-skills add mchawa/eidos` (Python without Node), while `CNT-EIDOS-PLUGIN` owns root `AGENTS.md` / conditional `CLAUDE.md` managed-block onboarding and bidirectional CLI-to-skill SemVer skew diagnostics (`CMP-AGENT-ONBOARDING`). `agentskills.io` package conformance across `skills/` is enforced directly in `tests/test_plugin.py` during CI and `pytest`.

## Internal Structure & Key Mechanisms
- **Canonical Multi-Skill Catalog & External `skills.sh` Distribution (`DEC-PLUGIN-MULTI-SKILL-CATALOG`, `DEC-PLUGIN-DELEGATE-SKILL-INSTALL-TO-NPX-SKILLS`, `DEC-PLUGIN-DELTA-BLAST-RADIUS-RECONCILIATION`, `DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES`)**: Top-level `skills/` hosts 5 self-contained `agentskills.io` skills (`eidos` `<= 2,050` words + 1-level-deep `references/setup.md` `<= 650` words, `eidos-spec` `<= 2,250`, `eidos-plan` `<= 1,650`, `eidos-ops` `<= 850`, and `eidos-memory` `<= 450`, catalog version `6.1.0`) installed via `npx skills add mchawa/eidos` or `uvx npx-skills add mchawa/eidos`, with zero duplicate skill trees packaged inside the Python wheel. Alongside the 5-Dimension SpecDelta review, `skills/eidos-plan/SKILL.md` (with a compact Workflow B pointer in `skills/eidos/SKILL.md`) enforces an opt-in **Zero-Repo Comprehension** Check (`dlt-*.md` alone, zero repo/context/history) and a pre-draft/post-revision **YAGNI** Zoom-Out Gate within existing word ceilings.
- **Canonical Root `AGENTS.md` & Conditional `CLAUDE.md` Onboarding (`CMP-AGENT-ONBOARDING`, `DEC-PLUGIN-AGENTS-MD-MANAGED-BLOCK`, `DEC-PLUGIN-MONOREPO-ROOT-ROUTING`)**: `eidos init` projects one target-free, hash-stamped `agents-md` managed block from `assets/onboarding/agents-md.md` into the enclosing Git root's `AGENTS.md` (automatically listing discovered monorepo sub-project `eidos/` paths) and conditionally bridges root `CLAUDE.md` (`@AGENTS.md`) strictly when `CLAUDE.md` or `.claude/` exists; user content outside markers is never modified.
- **Decoupled Skill Versioning & Bidirectional Multi-Skill Skew Diagnostics (`CMP-AGENT-ONBOARDING`, `DEC-PLUGIN-DECOUPLED-VERSION`, `INV-DOCTOR-SKILL-SKEW-DETECTION`)**: Compares installed `eidos/SKILL.md` and any installed sibling companion skills in `EIDOS_SKILL_NAMES` (`eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`) (`metadata.version` and optional `metadata.min_cli_version`, discovered generically across `.agents/skills/` and top-level `.<client>/skills/` with symlink containment) against `assets/onboarding/VERSION` and `get_cli_release_semver()`, reporting deterministic statuses (`not_installed`, `invalid`, `cli_too_old`, `outdated`, `newer`, `up_to_date`) in `eidos doctor` alongside non-blocking PyPI CLI update checks.

## Quality Attributes & Operational Policies
- **Non-Destructive File Safety**: Rejects symlinked `AGENTS.md` / `CLAUDE.md` targets, refuses to overwrite hand-edited managed blocks without `--force`, and never overwrites malformed markers even under `--force`.
- **Test-Enforced `agentskills.io` Conformance & Dual-Tier Behavioral Evals (`DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS`)**: `tests/test_plugin.py` enforces `SKILL.md` frontmatter, skill directory naming parity across all 5 canonical skills, 1-level-deep `references/` (`skills/eidos/references/setup.md`), strict SemVer 2.0.0 strings on `metadata.version` and `metadata.min_cli_version`, word ceilings, live CLI parity, `.agents/skills/` mirror parity, and publisher `VERSION` parity directly in `pytest` and CI. Complementing static conformance, `tests/skill_evals/scenarios.yaml` and `tests/test_behavioral_evals.py` provide offline PR CI contract verification plus on-demand dual-tier Antigravity (`agy`) headless behavioral evals (Tier 1 structured decision checks + Tier 2 isolated Git sandbox runs graded by Eidos disk gates, tool-call trajectories, and fresh-context LLM-as-a-Judge rubrics with A/B `--compare-ref`/`--ablate` benchmarking).
